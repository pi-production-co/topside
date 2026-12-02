"""
Roles: who may see and change what.

Each job role on an Employee (Owner, Office, Dispatcher, Sales, Project manager,
Crew lead, Laborer) has a matching permission group named "Role - <name>".
Linking a login to an employee puts that login in the matching group, so the
person sees only what their role needs. Crew leads and laborers get no admin
permissions at all: they work from "My day".

The permission table below is the single place to change the defaults. Groups
are created once (at migrate, or with `manage.py setup_roles`) and are never
overwritten afterwards, so you can fine-tune a role under Setup > Roles and it
stays that way. `manage.py setup_roles --reset` puts every role back to these
defaults.

Pure Python (no HTML) so it can be unit-tested.
"""
from django.contrib.auth.models import Group, Permission

from .models import Employee

PREFIX = "Role - "
OPS = {"v": "view", "a": "add", "c": "change", "d": "delete", "p": "approve"}

# Related records edited inside their parent's page must travel with it.
FAMILIES = {
    "customers": ["contact", "property", "building"],
    "estimates": ["estimate", "estimateline", "measurementreport", "roofsection", "inspection", "inspectionarea", "changeorder", "changeorderline"],
    "money": ["invoice", "invoiceline", "payment", "contract"],
    "claims": ["insuranceclaim", "claimamount"],
    "materials": ["materialorder", "materialorderline", "orderreceipt", "orderreceiptline", "supplier", "pricebookitem", "materiallist", "materiallistitem", "materialtemplate", "materialtemplateitem"],
    "subs": ["subcontractor", "subworkorder", "subpayment"],
    "paperwork": ["permit", "warranty"],
    "jobfiles": ["jobfile", "note", "communication"],
    "checklists": ["checklisttemplate", "checklisttemplateitem", "jobchecklist", "jobchecklistitem"],
}

ALL_CORE = [
    "stagedefinition", "contact", "property", "building", "employee", "employeepayrate", "crew", "subcontractor", "job", "jobstagehistory",
    "inspection", "inspectionarea", "measurementreport", "roofsection", "pricebookitem", "estimate", "estimateline", "contract", "insuranceclaim",
    "claimamount", "supplier", "materialorder", "materialorderline", "scheduleentry", "visitline", "timeentry", "subworkorder", "subpayment",
    "invoice", "invoiceline", "payment", "jobfile", "permit", "warranty", "note", "communication", "brandsettings",
    "checklisttemplate", "checklisttemplateitem", "jobchecklist", "jobchecklistitem",
    "materiallist", "materiallistitem", "materialtemplate", "materialtemplateitem", "prospect", "expenseaccount", "bill", "billline", "billpayment", "creditmemo", "account", "accountmap", "journalentry", "journalline", "bankaccount", "bankimport", "banktransaction", "reconciliation", "monthclose", "qbdlink", "qbdjob", "qbdrecord", "leadalertsettings", "leadlog", "snippet", "leademail", "inboxstatus", "mailboxlink",
    "task", "tasktemplate", "tasktemplateitem", "jobkit", "jobkituse", "dailyreport", "intakequestion", "jobphase", "phasetemplate", "phasetemplateitem", "changeorder", "changeorderline", "orderreceipt", "orderreceiptline",
    "stagemessage", "stagemessagesent", "apikey", "stripesettings", "callsettings", "callrecord", "calllisten", "leadsequence", "leadsequencestep", "sequencesend", "roofplan", "roofpin", "marketingsettings", "marketingpost",
    "stormsettings", "stormevent", "stormbatch", "stormrecipient", "afterhourssettings", "afterhoursalert", "feedback",
]


def _expand(spec):
    """{'customers': 'vac', 'job': 'v'} -> {'contact': 'vac', 'property': 'vac', 'job': 'v'}"""
    out = {}
    for key, ops in spec.items():
        for model in FAMILIES.get(key, [key]):
            out[model] = "".join(sorted(set(out.get(model, "")) | set(ops), key="vacdp".index))
    return out


# The Executive role: sees and works almost everything, reports and the books included, but never deletes, and has none of the setup,
# import or cleanup tools. Models left out here (or view-only) are the ones those tools edit.
EXEC_VIEW_ONLY = [
    "employee", "employeepayrate", "crew", "stagedefinition", "pricebookitem", "stormevent", "stormbatch", "stormrecipient", "afterhoursalert", "leadlog", "leademail", "snippet",
    "callrecord", "calllisten", "tasktemplate", "tasktemplateitem", "checklisttemplate", "checklisttemplateitem", "intakequestion", "jobkit", "phasetemplate", "phasetemplateitem",
    "materialtemplate", "materialtemplateitem", "expenseaccount", "bill", "billline", "billpayment", "creditmemo", "account", "accountmap", "journalentry", "journalline",
    "bankaccount", "bankimport", "banktransaction", "reconciliation", "monthclose", "jobstagehistory", "jobkituse",
]
EXEC_NONE = [
    "brandsettings", "apikey", "stripesettings", "callsettings", "leadalertsettings", "marketingsettings", "stormsettings", "afterhourssettings", "mailboxlink", "inboxstatus",
    "qbdlink", "qbdjob", "qbdrecord", "stagemessage", "stagemessagesent", "leadsequence", "leadsequencestep", "sequencesend",
]
EXECUTIVE = {**{m: "vac" for m in ALL_CORE if m not in EXEC_NONE}, **{m: "v" for m in EXEC_VIEW_ONLY}, "marketingpost": "vacp"}

# role key (Employee.Role value) -> {model or family: operations}.  v=view a=add c=change d=delete
ROLE_TABLE = {
    "owner": {**{m: "vacd" for m in ALL_CORE}, "marketingpost": "vacdp"},
    "executive": EXECUTIVE,
    "office": {
        "stormsettings": "vac", "stormevent": "vac", "stormbatch": "vac", "stormrecipient": "v",
        "afterhourssettings": "vac", "afterhoursalert": "v",
        # Office may delete everything it works with, except money (invoices, payments, contracts), which only the owner can remove.
        "customers": "vacd", "prospect": "vacd", "job": "vacd", "jobstagehistory": "v", "jobfiles": "vacd", "estimates": "vacd", "money": "vac", "claims": "vacd",
        "scheduleentry": "vacd", "visitline": "vacd", "timeentry": "vacd", "employee": "vac", "crew": "v", "materials": "vacd", "subs": "vacd", "paperwork": "vacd",
        "stagedefinition": "v", "stagemessage": "v", "stagemessagesent": "v", "checklists": "vacd", "expenseaccount": "v", "bill": "v", "billline": "v", "billpayment": "v", "creditmemo": "v", "account": "v", "accountmap": "v", "journalentry": "v", "journalline": "v", "bankaccount": "v", "bankimport": "v", "banktransaction": "v", "reconciliation": "v", "monthclose": "v",
        "task": "vacd", "tasktemplate": "vacd", "tasktemplateitem": "vacd", "jobkit": "vacd", "jobkituse": "v", "dailyreport": "vacd", "intakequestion": "vacd", "jobphase": "vacd", "phasetemplate": "vacd", "phasetemplateitem": "vacd",
    },
    "dispatcher": {
        "task": "vac", "dailyreport": "vac", "jobphase": "v",
        "scheduleentry": "vacd", "visitline": "vacd", "contact": "vac", "property": "vac", "building": "vac", "job": "v", "jobstagehistory": "v", "jobfile": "v",
        "note": "vac", "communication": "vac", "crew": "vac", "employee": "v", "timeentry": "v", "subcontractor": "v", "subworkorder": "v",
        "materialorder": "v", "materialorderline": "v", "materiallist": "v", "materiallistitem": "v", "stagedefinition": "v",
    },
    "sales": {
        "customers": "vac", "prospect": "vac", "job": "vac", "jobstagehistory": "v", "jobfiles": "vac", "estimates": "vac", "claims": "vac",
        "scheduleentry": "v", "visitline": "v", "invoice": "v", "invoiceline": "v", "stagedefinition": "v", "task": "vac", "jobphase": "v",
    },
    "pm": {
        "job": "vac", "jobstagehistory": "v", "jobfiles": "vac", "scheduleentry": "vac", "visitline": "vac", "contact": "v", "property": "v", "building": "v", "estimate": "v",
        "estimateline": "v", "materials": "vac", "subs": "vac", "timeentry": "vac", "crew": "v", "employee": "v", "paperwork": "vac",
        "insuranceclaim": "v", "claimamount": "v", "invoice": "v", "invoiceline": "v", "stagedefinition": "v", "checklists": "vac", "task": "vac", "jobphase": "vac",
    },
    "warehouse": {
        # Tracks materials: material lists, checking items off, purchase orders and suppliers. Sees jobs and where they are, nothing about money.
        "materiallist": "vac", "materiallistitem": "vacd", "materialorder": "vac", "materialorderline": "vacd", "supplier": "vac",
        "pricebookitem": "v", "materialtemplate": "v", "materialtemplateitem": "v",
        "job": "v", "contact": "v", "property": "v", "building": "v", "scheduleentry": "v", "stagedefinition": "v",
    },
    "bookkeeper": {
        # Keeps the books: sees jobs, customers and what was ordered, hired and worked, may record payments (not delete them), adds vendors,
        # and owns the list of expense accounts. Cannot delete expense accounts: only the owner can reopen a closed month or delete one (core/books.py).
        "expenseaccount": "vac", "bill": "vac", "billline": "vac", "billpayment": "vac", "creditmemo": "vac", "account": "vac", "accountmap": "vac", "journalentry": "vac", "journalline": "vac", "bankaccount": "vac", "bankimport": "vac", "banktransaction": "vac", "reconciliation": "vac", "monthclose": "va", "qbdjob": "v", "qbdrecord": "v", "supplier": "vac", "payment": "vac", "invoice": "v", "invoiceline": "v", "contract": "v",
        "job": "v", "contact": "v", "property": "v", "building": "v", "stagedefinition": "v", "pricebookitem": "v",
        "subcontractor": "v", "subworkorder": "v", "subpayment": "v", "employee": "v", "timeentry": "v",
        "materialorder": "v", "materialorderline": "v", "orderreceipt": "v", "orderreceiptline": "v",
    },
    "accountant": {
        # The outside accountant: reads everything the books are made from, signs off a closed month, changes nothing else. Needs two-step sign-in (core/books.py).
        "expenseaccount": "v", "bill": "v", "billline": "v", "billpayment": "v", "creditmemo": "v", "account": "v", "accountmap": "v", "journalentry": "v",
        "journalline": "v", "bankaccount": "v", "bankimport": "v", "banktransaction": "v", "reconciliation": "v", "monthclose": "vc", "qbdjob": "v", "qbdrecord": "v",
        "invoice": "v", "invoiceline": "v", "payment": "v", "contract": "v", "supplier": "v", "subcontractor": "v", "subworkorder": "v", "subpayment": "v",
        "job": "v", "contact": "v", "property": "v", "building": "v", "stagedefinition": "v", "employee": "v", "timeentry": "v",
    },
    "marketing": {
        # Builds and approves posts from job photos. Sees jobs and their photos, nothing about money.
        "marketingpost": "vacdp", "marketingsettings": "vac", "jobfile": "v", "job": "v", "property": "v", "contact": "v", "stagedefinition": "v",
    },
    "crew_lead": {},      # My day only
    "laborer": {},        # My day only
}

# Extra (non-core) permissions for the owner role: managing logins and roles.
OWNER_AUTH = {"user": "vacd", "group": "vacd"}

MANAGED = [PREFIX + dict(Employee.Role.choices)[k] for k in ROLE_TABLE]


def is_executive(user):
    """Executives never reach imports, cleanup or setup, even where an ordinary change permission would let them in."""
    if not user.is_authenticated:
        return False
    if not hasattr(user, "_is_executive"):                  # the menu asks once per entry; ask the database once per request
        names = set(user.groups.values_list("name", flat=True))
        user._is_executive = group_name("executive") in names and group_name("owner") not in names      # an owner who is also an executive is still an owner
    return user._is_executive


def group_name(role):
    return PREFIX + dict(Employee.Role.choices)[role]


def codenames(role):
    """Set of (app_label, codename) the role is granted."""
    out = set()
    for model, ops in _expand(ROLE_TABLE[role]).items():
        out |= {("core", f"{OPS[o]}_{model}") for o in ops}
    if role == "owner":
        out |= {("auth", f"{OPS[o]}_{m}") for m, ops in OWNER_AUTH.items() for o in ops}
    return out


def _perm_objects(role):
    pairs = codenames(role)
    perms = list(Permission.objects.filter(content_type__app_label__in={a for a, _ in pairs}).select_related("content_type"))
    found = [p for p in perms if (p.content_type.app_label, p.codename) in pairs]
    return found, pairs


def ensure_groups(reset=False):
    """
    Create the role groups. Existing groups keep any changes made by hand unless
    reset=True. Returns {group name: 'created' | 'kept' | 'reset'}.
    """
    result = {}
    for role in ROLE_TABLE:
        name = group_name(role)
        group, created = Group.objects.get_or_create(name=name)
        if created or reset:
            found, pairs = _perm_objects(role)
            missing = pairs - {(p.content_type.app_label, p.codename) for p in found}
            if missing:
                raise RuntimeError(f"Role table names permissions that do not exist: {sorted(missing)}")
            group.permissions.set(found)
            result[name] = "created" if created else "reset"
        else:
            result[name] = "kept"
    return result


# --------------------------------------------------------------------------
# Keep a login's group in step with its employee record
# --------------------------------------------------------------------------
def sync_user(user, role, active=True, extra_roles=()):
    """Put the user in the group for `role` and for each of `extra_roles` (and no other role group), so what they may do is the roles combined.
    Employees with logins use the admin site."""
    managed = Group.objects.filter(name__in=MANAGED)
    user.groups.remove(*managed)
    if active:
        for r in dict.fromkeys([role, *extra_roles]):
            if r not in ROLE_TABLE:
                continue
            group, _ = Group.objects.get_or_create(name=group_name(r))
            if not group.permissions.exists() and ROLE_TABLE[r]:
                ensure_groups()
                group.refresh_from_db()
            user.groups.add(group)
    if not user.is_staff:
        user.is_staff = True
        user.save(update_fields=["is_staff"])


def unlink_user(user):
    user.groups.remove(*Group.objects.filter(name__in=MANAGED))


# --------------------------------------------------------------------------
# Sidebar visibility (Unfold calls these with the request)
# --------------------------------------------------------------------------
def _sees(*models, app="core"):
    def check(request):
        u = request.user
        return any(u.has_perm(f"{app}.view_{m}") or u.has_perm(f"{app}.change_{m}") for m in models)
    return check


sees_job = _sees("job")
sees_schedule = _sees("scheduleentry")
sees_contact = _sees("contact")
sees_prospect = _sees("prospect")
sees_task_template = _sees("tasktemplate")
sees_job_kit = _sees("jobkit")
sees_intake_question = _sees("intakequestion")
sees_phase_template = _sees("phasetemplate")
sees_property = _sees("property")
sees_estimate = _sees("estimate")
sees_inspection = _sees("inspection")
sees_changeorder = _sees("changeorder")
sees_feedback = _sees("feedback")


def sees_sales_report(request):
    u = request.user
    can = lambda m: u.has_perm(f"core.view_{m}") or u.has_perm(f"core.change_{m}")
    return can("job") and can("estimate")
sees_calls = _sees("callrecord")
sees_invoice = _sees("invoice")
sees_claim = _sees("insuranceclaim")
sees_measurement = _sees("measurementreport")
sees_timeentry = _sees("timeentry")


def sees_corrections(request):
    return request.user.has_perm("core.change_timeentry")


def sees_reminders(request):
    return request.user.has_perm("core.change_scheduleentry")


def can_add_visit(request):
    """r388: the sidebar's "Book a visit" link and the Schedule page's "+ Add visit" button."""
    return request.user.has_perm("core.add_scheduleentry")


def may_profit(user):
    """Job costs and margins: only people who can already see invoices, time entries and material orders."""
    def can(model):
        return user.has_perm(f"core.view_{model}") or user.has_perm(f"core.change_{model}")
    return can("invoice") and can("timeentry") and can("materialorder")


def may_reviews(user):
    """Asking customers for reviews: people who can see jobs and log messages on them."""
    return (user.has_perm("core.view_job") or user.has_perm("core.change_job")) and user.has_perm("core.add_communication")


def sees_reviews(request):
    return may_reviews(request.user)


def may_claims(user):
    return user.has_perm("core.view_insuranceclaim") or user.has_perm("core.change_insuranceclaim")


def sees_claims_page(request):
    return may_claims(request.user)


def sees_pricebook_import(request):
    """Materials > Import price book: people who can both add and change price book items."""
    return request.user.has_perm("core.add_pricebookitem") and request.user.has_perm("core.change_pricebookitem")


def may_hcp_import(user):
    """The one-time Housecall Pro import: only people who can add AND delete jobs (the owner)."""
    return user.has_perm("core.add_job") and user.has_perm("core.delete_job") and user.has_perm("core.add_contact")


def may_change_job_number(user):
    """Changing a job's number can leave a customer holding a document that no longer matches: owner and admin logins only."""
    return may_hcp_import(user)


def sees_hcp_import(request):
    return may_hcp_import(request.user)


def sees_profit(request):
    return may_profit(request.user)


def sees_report_builder(request):
    from .report_views import may_view
    return may_view(request.user)


def sees_margin_report(request):
    return may_profit(request.user)


sees_employee = _sees("employee")
sees_crew = _sees("crew")
sees_sub = _sees("subcontractor")
sees_workorder = _sees("subworkorder")
sees_order = _sees("materialorder")
sees_supplier = _sees("supplier")
sees_books = _sees("expenseaccount")
sees_bills = _sees("bill")
sees_ledger = _sees("account")
sees_bank = _sees("bankaccount")
sees_close = _sees("monthclose")
sees_qbd = _sees("qbdjob")
sees_pricebook = _sees("pricebookitem")

sees_stage = _sees("stagedefinition")
sees_stagemessage = _sees("stagemessage")
sees_stagemessagesent = _sees("stagemessagesent")
sees_checklist_template = _sees("checklisttemplate")
sees_material_template = _sees("materialtemplate")
sees_user = _sees("user", app="auth")
sees_group = _sees("group", app="auth")


def may_people_sort(user):
    return user.has_perm("core.change_employee") and user.has_perm("core.add_subcontractor") and user.has_perm("core.change_scheduleentry") and not is_executive(user)


def sees_people_sort(request):
    return may_people_sort(request.user)


def may_insurance_scan(user):
    return user.has_perm("core.add_insuranceclaim") and user.has_perm("core.change_job") and not is_executive(user)


def sees_insurance_scan(request):
    return may_insurance_scan(request.user)


def sees_job_class_review(request):
    """Cleanup > Review job types: anyone who can change jobs."""
    return request.user.has_perm("core.change_job") and not is_executive(request.user)


def may_pmp_scan(user):
    return user.has_perm("core.change_job") and not is_executive(user)


def sees_pmp_scan(request):
    return may_pmp_scan(request.user)


def may_after_hours(user):
    return user.has_perm("core.change_afterhourssettings")


def sees_after_hours(request):
    return may_after_hours(request.user)


def may_storms(user):
    return user.has_perm("core.change_stormbatch") and user.has_perm("core.add_stormbatch")


def sees_storms(request):
    return may_storms(request.user)


def may_storm_settings(user):
    return user.has_perm("core.change_stormsettings")


def may_estimator_fix(user):
    return user.has_perm("core.change_job") and not is_executive(user)


def sees_estimator_fix(request):
    return may_estimator_fix(request.user)
