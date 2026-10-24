"""
Financial statements from the ledger (accounting E): profit and loss, balance sheet, cash flow, and profit by job. Pure data, no HTML.

Everything is computed from journal lines (accrual: income when invoiced, costs when billed). Nothing is stored. Each report returns the same shape so one
page and one CSV writer serve them all:
    {"title", "subtitle", "columns": [labels], "lines": [{"label", "depth", "amounts": [cents...], "kind": "head"|"row"|"parent"|"total"|"grand"}], "checks": [...]}
Where an account sits comes from its QuickBooks type (Account.qbo_type, set by the chart import).
* Profit and loss: Income, Cost of goods sold, Gross profit, Expenses, Operating income, Other income, Other expenses, Net income.
* Balance sheet: assets, liabilities and equity as of a date. Earnings since the ledger began appear in equity (prior years, and this year to date).
* Cash flow (indirect): net income, plus the change in every other balance sheet account, ending at the change in cash. It must agree with the cash accounts.
* Job profit: income and costs the ledger holds for each job (lines tagged with the job). In-house labor is not in the ledger until payroll is recorded.
"""
import csv
from calendar import monthrange
from datetime import date, timedelta
from io import StringIO

from django.db.models import Q, Sum

from .models import Account, AccountMap, BankAccount, Job, JournalLine

PL_SECTIONS = (("income", "Income"), ("cogs", "Cost of goods sold"), ("expense", "Expenses"), ("other_income", "Other income"), ("other_expense", "Other expenses"))
MAX_MONTHS = 24


def money(cents):
    c = int(cents or 0)
    return f"-${abs(c) / 100:,.2f}" if c < 0 else f"${c / 100:,.2f}"


# ---- where an account sits ----------------------------------------------------------------------------------------
def section(a, cash_ids=frozenset()):
    t = (a.qbo_type or "").strip().lower()
    if a.kind == "income":
        return "other_income" if t == "other income" else "income"
    if a.kind == "expense":
        return {"cost of goods sold": "cogs", "other expense": "other_expense", "other expenses": "other_expense"}.get(t, "expense")
    if a.kind == "asset":
        if a.pk in cash_ids or t == "bank":
            return "cash"
        return "fixed" if t in ("fixed assets", "fixed asset") else "other_asset" if t in ("other assets", "other asset") else "current_asset"
    if a.kind == "liability":
        return "long_liability" if t.startswith("long term") else "current_liability"
    return "equity"


def cash_ids():
    ids = set(BankAccount.objects.filter(kind="checking").values_list("account_id", flat=True))
    m = AccountMap.objects.filter(role="bank").first()
    if m:
        ids.add(m.account_id)
    return frozenset(ids)


# ---- dates ----------------------------------------------------------------------------------------------------------
def month_ends(first, last):
    """[(label, from, to)] for each calendar month touching first..last, clipped to the range."""
    out, d = [], date(first.year, first.month, 1)
    while d <= last and len(out) < MAX_MONTHS:
        end = date(d.year, d.month, monthrange(d.year, d.month)[1])
        out.append((d.strftime("%b %Y"), max(d, first), min(end, last)))
        d = end + timedelta(days=1)
    return out


def preset(name, today):
    if name == "this_month":
        return date(today.year, today.month, 1), today
    if name == "last_month":
        end = date(today.year, today.month, 1) - timedelta(days=1)
        return date(end.year, end.month, 1), end
    if name == "this_quarter":
        q = (today.month - 1) // 3 * 3 + 1
        return date(today.year, q, 1), today
    if name == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    if name == "all":
        return date(2000, 1, 1), today
    return date(today.year, 1, 1), today           # ytd


# ---- raw sums ---------------------------------------------------------------------------------------------------------
def _net(first=None, last=None, job=None):
    """{account id: debits - credits} for entries dated first..last (either may be open) and, if given, lines tagged with that job."""
    q = JournalLine.objects.all()
    if first:
        q = q.filter(entry__date__gte=first)
    if last:
        q = q.filter(entry__date__lte=last)
    if job:
        q = q.filter(job=job)
    return {r["account"]: (r["d"] or 0) - (r["c"] or 0) for r in q.values("account").annotate(d=Sum("debit_cents"), c=Sum("credit_cents"))}


def _depth(name):
    return name.count(":")


def _leaf(name):
    return name.rsplit(":", 1)[-1]


def _tree_rows(accts, per_col, sign):
    """Rows for one section with parents rolled up. accts: Accounts; per_col: [ {id: net debit} per column ]; sign +1 for debit-natural (expense), -1 for credit-natural."""
    own = {a.pk: [sign * c.get(a.pk, 0) for c in per_col] for a in accts}
    names = {a.pk: a.name for a in accts}
    rows = []
    for a in sorted(accts, key=lambda x: x.name.lower()):
        vals = own[a.pk]
        kids = [k for k in accts if k.name.startswith(a.name + ":")]
        roll = [v + sum(own[k.pk][i] for k in kids) for i, v in enumerate(vals)]
        if not any(roll) and not any(vals):
            continue
        rows.append({"label": _leaf(a.name), "depth": _depth(a.name), "amounts": roll if kids else vals, "kind": "parent" if kids else "row", "own": vals, "id": a.pk})
    return rows


def _with_parents(accts):
    """Add the parent accounts (QuickBooks names them Parent:Child) so a section shows its headings even when only a child had activity."""
    have = {a.name for a in accts}
    want = set()
    for a in accts:
        parts = a.name.split(":")
        for i in range(1, len(parts)):
            want.add(":".join(parts[:i]))
    extra = [a for a in Account.objects.filter(name__in=want - have) if a.kind == accts[0].kind] if accts else []
    return accts + extra


def _cols_sum(rows):
    n = len(rows[0]["own"]) if rows else 0
    return [sum(r["own"][i] for r in rows) for i in range(n)]


def _periods(first, last, by_month):
    cols = [("Total", first, last)]
    if by_month:
        cols = month_ends(first, last) + cols
    return cols


# ---- profit and loss -----------------------------------------------------------------------------------------------------
def profit_and_loss(first, last, by_month=False, job=None):
    cols = _periods(first, last, by_month)
    per_col = [_net(f, t, job) for _, f, t in cols]
    ids = {i for c in per_col for i in c}
    accts = [a for a in Account.objects.filter(pk__in=ids) if a.kind in ("income", "expense")]
    n = len(cols)
    by_sec = {k: [a for a in accts if section(a) == k] for k, _ in PL_SECTIONS}
    by_sec = {k: (_with_parents(v) if v else v) for k, v in by_sec.items()}
    lines, tot = [], {}
    for key, label in PL_SECTIONS:
        rows = _tree_rows(by_sec[key], per_col, -1 if key in ("income", "other_income") else 1)
        tot[key] = _cols_sum(rows) if rows else [0] * n
        lines.append({"label": label, "depth": 0, "amounts": [None] * n, "kind": "head"})
        lines += rows
        lines.append({"label": f"Total {label.lower()}", "depth": 0, "amounts": tot[key], "kind": "total"})
        if key == "cogs":
            gp = [tot["income"][i] - tot["cogs"][i] for i in range(n)]
            lines.append({"label": "Gross profit", "depth": 0, "amounts": gp, "kind": "grand"})
        if key == "expense":
            oi = [tot["income"][i] - tot["cogs"][i] - tot["expense"][i] for i in range(n)]
            lines.append({"label": "Net operating income", "depth": 0, "amounts": oi, "kind": "grand"})
    net = [tot["income"][i] - tot["cogs"][i] - tot["expense"][i] + tot["other_income"][i] - tot["other_expense"][i] for i in range(n)]
    lines.append({"label": "Net income", "depth": 0, "amounts": net, "kind": "grand"})
    sub = f"{first:%b %d, %Y} to {last:%b %d, %Y}, accrual basis"
    if job:
        sub += f", job {job.job_number or job.pk} only"
    return {"title": "Profit and loss", "subtitle": sub, "columns": [c[0] for c in cols], "lines": lines, "net": net, "checks": []}


# ---- balance sheet ----------------------------------------------------------------------------------------------------
BS_SECTIONS = (("cash", "Bank accounts"), ("current_asset", "Other current assets"), ("fixed", "Fixed assets"), ("other_asset", "Other assets"),
               ("current_liability", "Current liabilities"), ("long_liability", "Long-term liabilities"), ("equity", "Equity"))


def _earnings(upto, first=None):
    """Net income (income less expenses) for entries dated first..upto, in cents."""
    net = _net(first, upto)
    accts = Account.objects.filter(pk__in=list(net), kind__in=("income", "expense"))
    return sum(-net[a.pk] for a in accts)


def balance_sheet(as_of):
    net = _net(None, as_of)
    cash = cash_ids()
    accts = [a for a in Account.objects.filter(pk__in=list(net)) if a.kind in ("asset", "liability", "equity")]
    by_sec = {k: [a for a in accts if section(a, cash) == k] for k, _ in BS_SECTIONS}
    by_sec = {k: (_with_parents(v) if v else v) for k, v in by_sec.items()}
    lines, tot = [], {}
    for group, keys in (("ASSETS", ("cash", "current_asset", "fixed", "other_asset")), ("LIABILITIES AND EQUITY", ("current_liability", "long_liability", "equity"))):
        lines.append({"label": group, "depth": 0, "amounts": [None], "kind": "head"})
        for key in keys:
            label = dict(BS_SECTIONS)[key]
            sign = 1 if group == "ASSETS" else -1
            rows = _tree_rows(by_sec[key], [net], sign)
            for r in rows:
                r["depth"] += 1
            total = _cols_sum(rows) if rows else [0]
            if key == "equity":
                fy = date(as_of.year, 1, 1)
                this_year, prior = _earnings(as_of, fy), _earnings(fy - timedelta(days=1))
                rows += [{"label": "Net income, earlier years", "depth": 1, "amounts": [prior], "kind": "row", "own": [prior]},
                         {"label": "Net income, this year to date", "depth": 1, "amounts": [this_year], "kind": "row", "own": [this_year]}]
                total = [total[0] + prior + this_year]
            if not rows and key not in ("cash",):
                continue
            tot[key] = total
            lines.append({"label": label, "depth": 0, "amounts": [None], "kind": "head2"})
            lines += rows
            lines.append({"label": f"Total {label.lower()}", "depth": 0, "amounts": total, "kind": "total"})
        if group == "ASSETS":
            assets = sum(tot.get(k, [0])[0] for k in keys)
            lines.append({"label": "Total assets", "depth": 0, "amounts": [assets], "kind": "grand"})
    liab_eq = sum(tot.get(k, [0])[0] for k in ("current_liability", "long_liability", "equity"))
    lines.append({"label": "Total liabilities and equity", "depth": 0, "amounts": [liab_eq], "kind": "grand"})
    return {"title": "Balance sheet", "subtitle": f"As of {as_of:%b %d, %Y}, accrual basis", "columns": [f"{as_of:%b %d, %Y}"], "lines": lines,
            "checks": [{"label": "Assets equal liabilities plus equity", "ok": assets == liab_eq, "detail": money(assets - liab_eq)}]}


# ---- cash flow ----------------------------------------------------------------------------------------------------------
CF_SECTIONS = (("operating", "Operating activities", ("current_asset", "current_liability")),
               ("investing", "Investing activities", ("fixed", "other_asset")),
               ("financing", "Financing activities", ("long_liability", "equity")))


def cash_flow(first, last, by_month=False):
    cols = _periods(first, last, by_month)
    cash = cash_ids()
    n = len(cols)
    before = {}
    ends = {}
    for i, (_, f, t) in enumerate(cols):
        before[i], ends[i] = _net(None, f - timedelta(days=1)), _net(None, t)
    ids = {k for d in list(before.values()) + list(ends.values()) for k in d}
    accts = [a for a in Account.objects.filter(pk__in=ids) if a.kind in ("asset", "liability", "equity")]
    income = [_earnings(t, f) for _, f, t in cols]
    lines = [{"label": "Net income", "depth": 0, "amounts": income, "kind": "total"}]
    sec_totals = {}
    for key, label, parts in CF_SECTIONS:
        rows = []
        for a in sorted(accts, key=lambda x: x.name.lower()):
            if section(a, cash) not in parts:
                continue
            vals = [-(ends[i].get(a.pk, 0) - before[i].get(a.pk, 0)) for i in range(n)]       # a rise in what we are owed uses cash; a rise in what we owe (or put in) brings it
            rows.append({"label": a.name, "depth": 1, "amounts": vals, "kind": "row", "own": vals})
        rows = [r for r in rows if any(r["amounts"])]
        tot = _cols_sum(rows) if rows else [0] * n
        sec_totals[key] = tot
        lines.append({"label": label, "depth": 0, "amounts": [None] * n, "kind": "head"})
        lines += rows
        lines.append({"label": f"Net cash from {label.split()[0].lower()} activities", "depth": 0, "amounts": tot, "kind": "total"})
    net_change = [income[i] + sum(sec_totals[k][i] for k in sec_totals) for i in range(n)]
    actual = [sum(ends[i].get(a.pk, 0) - before[i].get(a.pk, 0) for a in accts if section(a, cash) == "cash") for i in range(n)]
    start_cash = [sum(before[i].get(a.pk, 0) for a in accts if section(a, cash) == "cash") for i in range(n)]
    lines.append({"label": "Net change in cash", "depth": 0, "amounts": net_change, "kind": "grand"})
    lines.append({"label": "Cash at the start", "depth": 0, "amounts": start_cash, "kind": "row"})
    lines.append({"label": "Cash at the end", "depth": 0, "amounts": [start_cash[i] + net_change[i] for i in range(n)], "kind": "grand"})
    ok = all(actual[i] == net_change[i] for i in range(n))
    return {"title": "Statement of cash flows", "subtitle": f"{first:%b %d, %Y} to {last:%b %d, %Y}, accrual basis", "columns": [c[0] for c in cols], "lines": lines,
            "checks": [{"label": "Change in cash agrees with the bank accounts", "ok": ok, "detail": ", ".join(money(net_change[i] - actual[i]) for i in range(n) if actual[i] != net_change[i])}]}


# ---- job profit ----------------------------------------------------------------------------------------------------------
def job_profit(first, last):
    """One row per job the ledger tagged anything to in the period: income, cost, margin. Sorted by margin, best first."""
    q = JournalLine.objects.filter(job__isnull=False, entry__date__gte=first, entry__date__lte=last).values("job", "account").annotate(d=Sum("debit_cents"), c=Sum("credit_cents"))
    accts = {a.pk: a for a in Account.objects.filter(pk__in={r["account"] for r in q})}
    per = {}
    for r in q:
        a = accts[r["account"]]
        if a.kind not in ("income", "expense"):
            continue
        row = per.setdefault(r["job"], {"income": 0, "cost": 0})
        if a.kind == "income":
            row["income"] += (r["c"] or 0) - (r["d"] or 0)
        else:
            row["cost"] += (r["d"] or 0) - (r["c"] or 0)
    jobs = {j.pk: j for j in Job.objects.filter(pk__in=list(per)).select_related("primary_contact", "site")}
    rows = []
    for jid, v in per.items():
        j = jobs.get(jid)
        margin = v["income"] - v["cost"]
        rows.append({"job": j, "id": jid, "number": (j.job_number or f"#{jid}") if j else f"#{jid}", "customer": j.primary_contact.name if j else "", "income": v["income"], "cost": v["cost"],
                     "margin": margin, "pct": round(margin / v["income"] * 100, 1) if v["income"] else None})
    rows.sort(key=lambda r: -r["margin"])
    tot = {"income": sum(r["income"] for r in rows), "cost": sum(r["cost"] for r in rows)}
    tot["margin"] = tot["income"] - tot["cost"]
    return {"rows": rows, "total": tot, "range": (first, last)}


# ---- CSV ---------------------------------------------------------------------------------------------------------------------
def _safe(text):
    text = str(text or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def as_csv(report):
    out = StringIO()
    w = csv.writer(out)
    w.writerow([report["title"]])
    w.writerow([report["subtitle"]])
    w.writerow([])
    w.writerow([""] + report["columns"])
    for ln in report["lines"]:
        w.writerow(["  " * ln["depth"] + _safe(ln["label"])] + ["" if a is None else f"{a / 100:.2f}" for a in ln["amounts"]])
    return out.getvalue()


def job_csv(rep):
    out = StringIO()
    w = csv.writer(out)
    w.writerow(["Job", "Customer", "Income", "Costs", "Margin", "Margin %"])
    d = lambda c: f"{c / 100:.2f}"      # noqa: E731
    for r in rep["rows"]:
        w.writerow([_safe(r["number"]), _safe(r["customer"]), d(r["income"]), d(r["cost"]), d(r["margin"]), "" if r["pct"] is None else r["pct"]])
    t = rep["total"]
    w.writerow(["TOTAL", "", d(t["income"]), d(t["cost"]), d(t["margin"]), ""])
    return out.getvalue()


# ---- general ledger -------------------------------------------------------------------------------------------------------
def general_ledger(first, last, account=None):
    """Every account with activity (or just `account`): opening balance, each line with a running balance, closing balance. Balances are in the account's
    natural sign (debit for assets and expenses, credit for the rest). Returns {"accounts": [{account, opening, lines, closing}], "range"}."""
    before = _net(None, first - timedelta(days=1))
    q = JournalLine.objects.filter(entry__date__gte=first, entry__date__lte=last).select_related("entry", "account", "job").order_by("account__code", "account__name", "entry__date", "entry_id", "id")
    if account is not None:
        q = q.filter(account=account)
    by = {}
    for ln in q:
        by.setdefault(ln.account_id, []).append(ln)
    ids = set(by) | ({account.pk} if account is not None else {k for k, v in before.items() if v})
    out = []
    for a in Account.objects.filter(pk__in=ids).order_by("code", "name"):
        sign = 1 if a.debit_normal else -1
        bal = sign * before.get(a.pk, 0)
        opening, rows = bal, []
        for ln in by.get(a.pk, []):
            bal += sign * (ln.debit_cents - ln.credit_cents)
            rows.append({"date": ln.entry.date, "entry": ln.entry, "memo": ln.memo or ln.entry.memo, "job": ln.job, "debit": ln.debit_cents, "credit": ln.credit_cents, "balance": bal})
        out.append({"account": a, "opening": opening, "lines": rows, "closing": bal})
    return {"accounts": out, "range": (first, last)}


def general_ledger_csv(rep):
    out = StringIO()
    w = csv.writer(out)
    w.writerow(["Account", "Date", "Entry", "Kind", "Memo", "Job", "Debit", "Credit", "Balance"])
    d = lambda c: f"{c / 100:.2f}"      # noqa: E731
    for blk in rep["accounts"]:
        a = blk["account"]
        w.writerow([_safe(str(a)), "", "", "", "Opening balance", "", "", "", d(blk["opening"])])
        for r in blk["lines"]:
            w.writerow([_safe(str(a)), r["date"].isoformat(), r["entry"].number, r["entry"].get_source_display(), _safe(r["memo"]), r["job"].job_number if r["job"] else "",
                        d(r["debit"]) if r["debit"] else "", d(r["credit"]) if r["credit"] else "", d(r["balance"])])
        w.writerow([_safe(str(a)), "", "", "", "Closing balance", "", "", "", d(blk["closing"])])
    return out.getvalue()
