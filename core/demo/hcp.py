"""Make a believable, completely fictional pair of Housecall Pro export files, for demos of the importer.

    python manage.py demo_hcp_files --out demo_files

writes demo_files/customers.csv and demo_files/jobs.csv in the same columns Housecall Pro exports. Nothing in them is real: names are made up,
phones are in the 555-01xx range reserved for fiction, emails use example.com. They include the quirks the importer exists for:
segment jobs (1800-1, 1800-2) that are really extra days, a price entered on two segments by mistake, repeat services that share a
number family, a months-long commercial job with a dozen day segments, employees who are really subcontractors, insurance work,
and the odd bad row (no address, a duplicate job number, a bad email).
Pure data layer (no Django) so it can be unit-tested.
"""
import csv
import io
import random
from datetime import datetime, timedelta, timezone

CUST_COLS = ["First Name", "Last Name", "Display Name", "Mobile Number", "Home Number", "Email", "Company", "Tags", "Notes", "ID",
             "Customer Type", "Customer notifications enabled", "Lead Source", "Customer created at", "Do Not Service",
             "Address_1 Street Line 1", "Address_1 Street Line 2", "Address_1 City", "Address_1 State", "Address_1 Postal Code", "Address_1 Notes",
             "Address_2 Street Line 1", "Address_2 Street Line 2", "Address_2 City", "Address_2 State", "Address_2 Postal Code", "Address_2 Notes"]
JOB_COLS = ["Job #", "Customer name", "Job description", "Job status", "Address", "Job created date", "Job scheduled start date",
            "Assigned employees", "Job amount", "Due amount"]

FIRST = ["Avery", "Blake", "Casey", "Devon", "Ellis", "Finley", "Gray", "Harper", "Indigo", "Jules", "Kendall", "Logan", "Morgan", "Noel", "Oakley",
         "Parker", "Quinn", "Reese", "Sage", "Tatum", "Umber", "Vale", "Wren", "Xan", "Yael", "Zion"]
LAST = ["Alder", "Birch", "Cedar", "Dogwood", "Elmwood", "Fernley", "Gladwell", "Hawthorne", "Ironwood", "Juniper", "Kestrel", "Larkspur",
        "Maplewood", "Nettleton", "Oakhurst", "Pinecrest", "Quillfeather", "Redwater", "Stonebridge", "Thornfield", "Underhill", "Valleyview"]
STREETS = ["Meadow Ln", "Harbor Rd", "Sycamore Dr", "Lantern Way", "Foxglove Ct", "Orchard St", "Bramble Ave", "Cobalt Blvd", "Summit Pl", "Willow Bend"]
CITIES = [("Little Rock", "72205"), ("Conway", "72032"), ("Benton", "72015"), ("Maumelle", "72113"), ("Cabot", "72023")]
COMPANIES = ["Brightwater Dental (demo)", "Tepa Mercantile (demo)", "Northfield Storage (demo)", "Lakeside Church (demo)"]
CREW = ["Jo Whitaker", "Dee Ortiz", "Marcus Bell", "Ray Castillo", "Tina Park", "Luis Vega"]
SUBS = ["Ridgeline Roofing (demo)", "Mateo Silva"]       # a company name and a personal name, both really subcontractors
REPAIR = ["Repair leak around chimney", "Replace damaged shingles after storm", "Reseal flashing", "Pipe boot replacement", "Ridge cap repair"]
CARRIERS = ["State Farm", "Allstate", "USAA", "Farmers"]
TZ = timezone(timedelta(hours=-5))


def _iso(dt):
    return dt.astimezone(TZ).isoformat(timespec="seconds")


def _money(cents):
    return f"${cents / 100:,.2f}"


def build(today=None, seed=7, customers=60):
    """Return (customer_rows, job_rows): lists of dicts keyed by CUST_COLS / JOB_COLS."""
    rnd = random.Random(seed)
    today = today or datetime.now(TZ)
    custs, jobs = [], []

    def new_customer(first, last, company="", **extra):
        n = len(custs) + 1
        city, zipc = rnd.choice(CITIES)
        street = f"{rnd.randint(10, 9800)} {rnd.choice(STREETS)}"
        row = {"First Name": first, "Last Name": last, "Display Name": f"{first} {last}", "Mobile Number": f"501555{n % 100:02d}{(n * 7) % 100:02d}"[:10],
               "Email": f"{first}.{last}{n}@example.com".lower(), "Company": company, "ID": f"cus_demo_{n:04d}",
               "Customer Type": "business" if company else "homeowner", "Customer notifications enabled": "true", "Lead Source": rnd.choice(["Website", "Referral", "Yard sign", "Canvass"]),
               "Customer created at": _iso(today - timedelta(days=rnd.randint(30, 900))), "Address_1 Street Line 1": street,
               "Address_1 City": city, "Address_1 State": "AR", "Address_1 Postal Code": zipc}
        row.update(extra)
        custs.append(row)
        return row

    def address_of(c):
        return f"{c['Address_1 Street Line 1']}, {c['Address_1 City']}, {c['Address_1 State']} {c['Address_1 Postal Code']}"

    def add_job(num, c, desc, status, amount, created, start=None, people=(), due=0):
        jobs.append({"Job #": f'="{num}"', "Customer name": c["Display Name"], "Job description": desc, "Job status": status, "Address": address_of(c),
                     "Job created date": _iso(created), "Job scheduled start date": _iso(start) if start else "",
                     "Assigned employees": ", ".join(people), "Job amount": _money(amount), "Due amount": _money(due)})

    for i in range(customers):
        new_customer(FIRST[i % len(FIRST)], LAST[(i * 5) % len(LAST)])
    for name in COMPANIES:
        new_customer(name.split()[0], "Facilities", company=name)
    custs[3]["Do Not Service"] = "true"
    custs[4]["Customer notifications enabled"] = "false"
    custs[5]["Email"] = "not-an-email"
    custs[6]["Tags"] = "No Review"

    n = 29000100
    homeowners = custs[:customers]

    for c in homeowners[:36]:                                           # plain finished jobs, one each
        n += 3
        when = today - timedelta(days=rnd.randint(20, 700))
        add_job(n, c, rnd.choice(REPAIR), "Completed", rnd.choice([35000, 62500, 120000, 485000, 912500, 1485000]), when, when + timedelta(days=2),
                rnd.sample(CREW, 2))

    c = homeowners[36]                                                  # a normal install with zero-dollar extra-day segments
    base = today - timedelta(days=75)
    add_job("29000410-1", c, "Full tear-off and shingle install", "Completed", 1185000, base, base + timedelta(days=3), CREW[:3])
    for k in (2, 3):
        add_job(f"29000410-{k}", c, f"Day {k}: continue install, cleanup", "Completed", 0, base + timedelta(days=k - 1), base + timedelta(days=k), CREW[:3])

    c = homeowners[37]                                                  # the price was typed on two segments by mistake
    base = today - timedelta(days=120)
    add_job("29000430-1", c, "Roof replacement", "Completed", 480000, base, base + timedelta(days=2), CREW[3:])
    add_job("29000430-2", c, "Day 2", "Completed", 480000, base + timedelta(days=1), base + timedelta(days=3), CREW[3:])

    c = homeowners[38]                                                  # a repeat service sharing the number family
    base = today - timedelta(days=330)
    add_job("29000450-1", c, "Roof replacement", "Completed", 480000, base, base + timedelta(days=3), CREW[:3])
    for k in range(2, 6):
        when = base + timedelta(days=60 * (k - 1))
        add_job(f"29000450-{k}", c, "Gutter cleaning", "Completed", 17900, when, when + timedelta(days=1), ["Dee Ortiz"])

    c = custs[customers]                                                # a months-long commercial job: a dozen day segments
    base = today - timedelta(days=95)
    add_job("29000500-1", c, "Commercial TPO re-roof, phase 1", "Completed", 14200000, base, base + timedelta(days=2), CREW + ["Ridgeline Roofing (demo)"])
    for k in range(2, 12):
        add_job(f"29000500-{k}", c, f"Phase work, day {k}", "Completed", 0, base + timedelta(days=7 * (k - 1)), base + timedelta(days=7 * (k - 1) + 1), CREW[:4])
    add_job("29000500-12", c, "Phase work, day 12", "In Progress", 0, today - timedelta(days=4), today - timedelta(days=1), CREW[:4])

    for i, c in enumerate(homeowners[39:47]):                           # insurance work: claim, adjuster and carrier names in the text
        n += 5
        when = today - timedelta(days=rnd.randint(10, 400))
        carrier = rnd.choice(CARRIERS)
        add_job(n, c, f"Storm damage. {carrier} claim #{rnd.randint(100000, 999999)}, adjuster visit scheduled", "Completed" if i % 2 else "In Progress",
                rnd.choice([1250000, 1980000, 865000]), when, when + timedelta(days=3), rnd.sample(CREW, 3) + (["Mateo Silva"] if i % 3 == 0 else []))

    for i, c in enumerate(homeowners[47:56]):                           # open jobs: scheduled ahead, waiting to be scheduled, in progress
        n += 7
        status = ["Scheduled", "Needs scheduling", "In Progress"][i % 3]
        start = today + timedelta(days=rnd.randint(2, 21)) if status == "Scheduled" else (today - timedelta(days=1) if status == "In Progress" else None)
        add_job(n, c, rnd.choice(["Roof replacement", "Gutter replacement", "Inspection and estimate", "Storm repair"]), status,
                (0 if status == "Needs scheduling" else rnd.choice([350000, 780000, 1325000])), today - timedelta(days=rnd.randint(1, 20)), start, rnd.sample(CREW + SUBS, 2) if start else ())

    n += 5                                                              # the odd bad rows the importer should cope with
    add_job(n, homeowners[56], "No address on file", "Completed", 54000, today - timedelta(days=200), people=["Tina Park"])
    jobs[-1]["Address"] = ""
    add_job(n + 1, homeowners[57], "Same job number used twice (first)", "Completed", 76000, today - timedelta(days=300))
    add_job(n + 1, homeowners[58], "Same job number used twice (second)", "Completed", 91000, today - timedelta(days=299))
    return custs, jobs


def to_csv(cols, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, "") for c in cols])
    return out.getvalue()
