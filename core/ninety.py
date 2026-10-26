"""
The connection to Ninety (the scorecard tool). Needs a personal access token in NINETY_API_TOKEN (Render environment); the address can be
changed with NINETY_API_URL (used by tests). Topside only WRITES scores; Ninety lets us read a week's score back to check it.

What each call is (Ninety API v1, https://api.public.ninety.io/v1/swagger):
  GET  /teams                                 test the token
  POST /scorecard/kpis/query                  the scorecard rows (Ninety calls them measurables / KPIs)
  POST /scorecard/kpis/{id}/scores            set one week's number {periodStartDate, value}
  GET  /scorecard/kpis/{id}/score?date=...    read one week's number back

The token is never shown, logged or put in an error message.
"""
import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_URL = "https://api.public.ninety.io/v1"
TIMEOUT = 25
MAX_PAGES = 20


class NinetyError(Exception):
    """A reason a call to Ninety did not work. The message is safe to show. auth=True means the token itself is the problem."""

    def __init__(self, message, auth=False):
        super().__init__(message)
        self.auth = auth


def _env(name):
    return os.environ.get(name, "").strip()


def configured():
    return bool(_env("NINETY_API_TOKEN"))


def _base():
    return (_env("NINETY_API_URL") or DEFAULT_URL).rstrip("/")


def _request(method, path, body=None):
    """One call. Returns the decoded JSON (or None for an empty answer). Retries once after a 429 (Ninety asks for a pause of a second)."""
    token = _env("NINETY_API_TOKEN")
    if not token:
        raise NinetyError("The Ninety token is not set up yet. Add NINETY_API_TOKEN on Render.", auth=True)
    data = json.dumps(body).encode() if body is not None else None
    for attempt in (1, 2):
        req = urllib.request.Request(_base() + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt == 1:
                time.sleep(1.1)
                continue
            if exc.code in (401, 403):
                raise NinetyError("Ninety did not accept the token. It may have expired or been removed. Make a new one in Ninety (User Settings, Developer Settings) and replace NINETY_API_TOKEN on Render.", auth=True)
            if exc.code == 404:
                raise NinetyError("Ninety could not find that scorecard row. It may have been deleted or archived.")
            if exc.code == 429:
                raise NinetyError("Ninety is asking us to slow down. Try again in a minute.")
            if exc.code == 400:
                raise NinetyError("Ninety did not accept that number.")
            raise NinetyError("Ninety had a problem. Try again in a few minutes.")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise NinetyError("Could not reach Ninety. Check the internet connection and try again.")
    raise NinetyError("Ninety is asking us to slow down. Try again in a minute.")


def check():
    """The teams the token belongs to: [{'id', 'name'}]. Proves the token works."""
    out = _request("GET", "/teams") or []
    return [{"id": t.get("id") or t.get("_id") or "", "name": t.get("name") or ""} for t in out if isinstance(t, dict)]


def weekly_rows():
    """Every active weekly scorecard row the token can see: [{'id', 'title', 'unit', 'owner', 'scorecards': [names]}]."""
    rows, page = [], 0
    while page < MAX_PAGES:
        out = _request("POST", "/scorecard/kpis/query", {"periodInterval": "weekly", "pageIndex": page, "pageSize": 100, "sortField": "title", "sortDirection": "ASC"}) or {}
        for k in out.get("items") or []:
            if k.get("type", "active") != "active" or k.get("isSmart"):                 # formula rows calculate themselves in Ninety
                continue
            rows.append({"id": k.get("_id") or k.get("id") or "", "title": k.get("title") or "", "unit": k.get("unit") or "number",
                         "owner": k.get("userFullName") or "", "scorecards": [s.get("name") or "" for s in (k.get("scorecards") or []) if isinstance(s, dict)]})
        total = int(out.get("totalPages") or 1)
        page += 1
        if page >= total or not out.get("items"):
            break
    return rows


def put_score(kpi_id, week_start, value):
    """Set one week's number. week_start is a date inside the week; Ninety snaps it to its own week."""
    if not kpi_id:
        raise NinetyError("That number has no Ninety row chosen yet.")
    return _request("POST", f"/scorecard/kpis/{kpi_id}/scores", {"periodStartDate": f"{week_start:%Y-%m-%d}T00:00:00.000Z", "value": value})


def get_score(kpi_id, day):
    """The number Ninety has for the week containing `day`, or None."""
    out = _request("GET", f"/scorecard/kpis/{kpi_id}/score?date={day:%Y-%m-%d}") or {}
    return out.get("value")
