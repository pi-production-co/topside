from django.db import migrations

NAME = "Operations checklist: Re-roofs and Service"

# (kind, text, required).  "h" = section heading.  Text ending in "..." was cut off in the original screenshots: finish the wording under Setup > Checklist templates.
ITEMS = [
    ("h", "Step One - Fundamentals", True),
    ("c", "Is the job labeled Sold in QuickBooks?", True),
    ("c", "Is the estimate approved and copied to the job?", True),
    ("c", "Have you been given the folder?", True),
    ("c", "Are pictures of the house and a copy of the estimate included in ...", True),
    ("h", "Step Two - Finer points", True),
    ("c", "Does this job require a permit?", False),
    ("c", "Are there any special instructions?", False),
    ("c", "Are there any additional jobs to schedule after the re-roof?", False),
    ("c", "Record colors and shingle types.", False),
    ("c", "Look for a possible spot on the calendar and block off time.", False),
    ("h", "Step Three - Action", True),
    ("c", "Send initial touch-base to customer.", False),
    ("c", "Review folder with quality control for issues, time needed, etc.", False),
    ("c", "Give copies of bid sheet to warehouse for stock review.", False),
    ("c", "Type up purchase order for supplier.", False),
    ("c", "Type up purchase order for subcontractor (including breakdown).", False),
    ("c", "Contact customer for scheduling.", False),
    ("c", "Book time on the calendar.", False),
    ("c", "Update date and assigned subcontractor in QuickBooks, change s ...", False),
    ("h", "Step Four - More action", True),
    ("c", "Review returned bid sheet for any items not covered in standard p ...", False),
    ("c", "Are there any special material orders that need to be made?", False),
    ("c", "Once confirmed, submit material purchase order to ABC (or QXO, ...", False),
    ("c", "State delivery date here:", False),
    ("c", "If there are any items on back order, check this box and list them ...", False),
    ("c", "Items on back order:", False),
    ("c", "Submit labor purchase order to subcontractor with included brea ...", False),
    ("c", "If permit is required, ensure it is paid for and copy is received for ...", False),
    ("c", "Add quality control visits for the job (pre-job, day-of QC, f ...", False),
    ("c", "Add final sales visit for original estimator and ma ...", False),
    ("c", "Check if order confirmation is received from ABC or supplier.", False),
    ("h", "Step Five - week of job", True),
    ("c", "Call and/or send reminder to customer with install date and mate ...", False),
    ("c", "Have you received supplier delivery confirmation?", False),
    ("c", "Check in with quality control to ensure they have everything need ...", False),
    ("c", "Any issues should go here (additional material needed, missing ite ...", False),
]


def add(apps, schema_editor):
    T = apps.get_model("core", "ChecklistTemplate")
    I = apps.get_model("core", "ChecklistTemplateItem")
    if T.objects.filter(name=NAME).exists():
        return
    t = T.objects.create(name=NAME, active=True, sort_order=10)
    I.objects.bulk_create([I(template=t, text=x, is_heading=(k == "h"), required=r, sort_order=n) for n, (k, x, r) in enumerate(ITEMS)])


def remove(apps, schema_editor):
    apps.get_model("core", "ChecklistTemplate").objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0039_checklist_sections_required")]
    operations = [migrations.RunPython(add, remove)]
