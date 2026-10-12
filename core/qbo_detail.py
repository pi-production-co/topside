"""
One job's QuickBooks "Job Profitability Detail" report (CSV): the job's cost split into pieces.

The report is a tree of headings with an Act. Cost and Act. Revenue column:
  Parts > Labor                       subcontractors
  Parts > P.O. ITEMS                  materials (tax and delivery lines are in there)
  Service > Payroll                   the company's own crews
  Other Charges > Credit Card Fee     card fees (cost), with the customer's surcharge as revenue
Anything else is "other". The pieces always add up to the report's TOTAL line.
"""
import csv

from .qbo_import import MAX_ROWS, QboFileError, _money, _norm


def parse(stream):
    header, c_cost, c_rev = None, None, None
    stack, got = [], {"materials": 0, "subs": 0, "labor": 0, "fees": 0, "other": 0}
    revenue = fee_revenue = 0
    total_cost = total_revenue = None
    for i, row in enumerate(csv.reader(stream)):
        if i > MAX_ROWS:
            raise QboFileError("That file has more than 200,000 lines.")
        if header is None:
            names = [_norm(c) for c in row]
            if "act. cost" in names:
                header, c_cost = row, names.index("act. cost")
                c_rev = names.index("act. revenue") if "act. revenue" in names else None
            elif i > 40:
                break
            continue
        label = row[0].strip() if row else ""
        if not label:
            continue
        cost = _money(row[c_cost]) if c_cost < len(row) else None
        rev = (_money(row[c_rev]) if c_rev is not None and c_rev < len(row) else None) or 0
        if label.lower().startswith("total"):
            name = label[5:].strip()
            if name == "":
                total_cost, total_revenue = cost or 0, rev
            else:
                while stack and stack.pop() != name:
                    pass
            continue
        if label.upper() == "TOTAL":
            total_cost, total_revenue = cost or 0, rev
            continue
        if cost is None:
            stack.append(label)
            continue
        path = [x.lower() for x in stack]
        low = label.lower()
        if "credit card fee" in low:
            kind = "fees"
            fee_revenue += rev
        elif any("p.o. items" in x for x in path):
            kind = "materials"
        elif "labor" in path:
            kind = "subs"
        elif "payroll" in low:
            kind = "labor"
        elif path[:1] == ["parts"]:
            kind = "materials"
        else:
            kind = "other"
        got[kind] += cost
        if kind != "fees":
            revenue += rev
    if header is None:
        raise QboFileError("That doesn't look like a Job Profitability Detail report. It needs columns named Act. Cost and Act. Revenue "
                           "(QuickBooks: Reports > Job Profitability Detail, pick the job, export to CSV).")
    if total_cost is None:
        total_cost = sum(got.values())
    got["other"] += total_cost - sum(got.values())               # whatever the pieces do not explain stays visible
    return {**got, "cost": total_cost, "revenue": revenue, "fee_revenue": fee_revenue}
