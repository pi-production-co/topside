"""
The help button (r330), called "Ask Topside" (r342): a small chat in the bottom-right corner of every page that helps people FIND pages ("where do I send a purchase order?").

What it is, and is not:
  * It only knows the pages this person may open: the sidebar plus the tab pages, checked with the same permission functions the menu uses. A page the person cannot open is never
    in what the AI service is shown, so it cannot be named. It sees no customers, jobs or money, and it changes nothing.
  * It answers in a couple of plain sentences and points to at most three of those pages. Links are checked against the same list, so the AI service cannot send anyone elsewhere.
  * Nothing is stored: no questions, answers or history on the server. The conversation lives in the browser page only and is gone when the page is left.
  * The question (and up to four earlier lines of the same chat) goes to Anthropic's API, which costs a small amount per question. Off unless ANTHROPIC_API_KEY is set on the host;
    CRM_ASSISTANT=0 switches it off even then. Each person is limited per hour and per day.
"""
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request

from django.conf import settings
from django.urls import Resolver404, resolve
from django.utils.module_loading import import_string

from . import menu, tabs

log = logging.getLogger(__name__)

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"
MAX_QUESTION = 400
MAX_HISTORY = 4
MAX_HISTORY_CHARS = 600
MAX_PAGES_SHOWN = 3
PER_HOUR, PER_DAY = 40, 200

# What a page is for, where its title alone would not say: url name -> words a person might use
HINTS = {
    "qbd_orders": "send material orders and subcontractor work orders to QuickBooks as purchase orders (PO)",
    "qbd_items": "match materials to QuickBooks items and unit sets",
    "qbd_link": "QuickBooks connection, settings and the Web Connector",
    "hcp_import": "import customers and jobs from Housecall Pro",
    "hcp_files": "import photos and files from Housecall Pro",
    "hcp_names": "fix business names that show a contact person's name",
    "pricebook_cleanup": "hide or delete price book items in bulk",
    "pricebook_from_qb": "make price book items from QuickBooks items",
    "merge_customers": "merge duplicate customers",
    "merge_jobs": "merge job segments",
    "usage": "which pages are used most",
    "backups": "backups and photo and file storage",
    "my_work": "everything assigned to me",
    "measurement_inbox": "roof measurement reports from Roofr and RoofOrders waiting for a job; add a report PDF",
    "tasks": "my to-do list and reminders",
    "getting_started": "a short guide for new users: first steps for my role and the welcome tour",
    "feedback": "tell the office something is confusing, not working, or an idea (send feedback)",
}

SYSTEM = (
    "You are \"Ask Topside\", the help button inside Topside, the business software of a roofing company. Staff ask you where to find things. "
    "You are given the list of pages THIS person can open: id, name, where it is in the menu, and sometimes what it is for. "
    "Answer in one to three short, plain, friendly sentences, with no jargon. Point to at most three pages, using only ids from the list. "
    "If nothing fits, say you could not find it and suggest asking the office. You cannot see or change any customer, job or money information, so never claim to, "
    "and never ask for names, passwords or private details. If asked to do something, say which page does it. "
    'Reply with JSON only, exactly like: {"answer": "...", "pages": ["p3", "p7"]}'
)


class AssistantError(Exception):
    """Something to tell the person in words (rate limit, service trouble). `detail` is the technical reason: shown to the owner only, and written to the log."""

    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail


def _why(exc):
    """Why a call to the AI service failed, in a short line with no secrets: what the service itself said, or the kind of network trouble."""
    if isinstance(exc, urllib.error.HTTPError):
        said = ""
        try:
            err = json.loads(exc.read().decode("utf-8", "replace")).get("error", {})
            said = f'{err.get("type", "")}: {err.get("message", "")}'.strip(": ")
        except Exception:
            pass
        text = f"The service answered HTTP {exc.code}" + (f" ({said})" if said else "")
    elif isinstance(exc, urllib.error.URLError):
        text = f"Could not reach the service ({exc.reason})"
    else:
        text = f"{type(exc).__name__}: {exc}"
    key = api_key()
    return (text.replace(key, "***") if key else text)[:300]


def api_key():
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def enabled():
    return bool(api_key()) and os.environ.get("CRM_ASSISTANT", "1").strip() != "0"


# ---- which pages this person may open ---------------------------------------------------------------------------------------------------------
def _door_titles():
    out = {}
    for _key, (title, _icon, families, _first) in menu.FAMILY_DOORS.items():
        for f in families:
            out[f] = title
    return out


def _hint(url):
    try:
        return HINTS.get(resolve(url).url_name, "")
    except Resolver404:
        return ""


def pages_for(request):
    """[{'id', 'title', 'where', 'url', 'hint'}] for every sidebar and tab page this person may open, without repeats."""
    seen, out = set(), []

    def add(title, where, url, hint=""):
        url = str(url or "")
        if not url or url in seen or not title:
            return
        seen.add(url)
        out.append({"id": f"p{len(out) + 1}", "title": str(title), "where": where, "url": url, "hint": hint or _hint(url)})

    for group in settings.NAVIGATION_FULL:
        for item in group.get("items", []):
            perm = item.get("permission")
            try:
                if perm and not (import_string(perm)(request) if isinstance(perm, str) else perm(request)):
                    continue
                add(item.get("title"), f'the "{group.get("title", "")}" part of the menu', item.get("link"))
            except Exception:                                                  # one odd menu entry must not break the helper
                log.warning("Assistant: a menu entry could not be read")
    doors = _door_titles()
    for family in tabs.FAMILIES:
        door = doors.get(family, family.replace("_", " ").title())
        for t in tabs.permitted(family, request):
            where = f'the "{door}" menu, "{t["label"]}" tab' if tabs.enabled() else f'the "{door}" area'
            if str(t["url"]) in seen:                                          # already listed from the full menu: say where it also sits
                for p in out:
                    if p["url"] == str(t["url"]) and tabs.enabled():
                        p["where"] = where
                continue
            add(t["label"], where, t["url"])
    return out


def page_list_text(pages):
    lines = []
    for p in pages:
        extra = f" (for: {p['hint']})" if p["hint"] else ""
        lines.append(f'{p["id"]}: {p["title"]} - {p["where"]}{extra}')
    return "\n".join(lines)


# ---- limits -----------------------------------------------------------------------------------------------------------------------------------
_hits = {}                      # (user id, window) -> times of recent questions; only times, never the questions. Per process, which is enough for one web worker (the Django cache here is a dummy one)
_lock = threading.Lock()


def _count(user, window, seconds, limit):
    """True and counts this question, unless the person has already asked `limit` questions in the last `seconds`."""
    now = time.time()
    with _lock:
        stamps = [t for t in _hits.get((user.pk, window), []) if now - t < seconds]
        if len(stamps) >= limit:
            _hits[(user.pk, window)] = stamps
            return False
        stamps.append(now)
        _hits[(user.pk, window)] = stamps
        return True


def check_limits(user):
    if not _count(user, "h", 3600, PER_HOUR) or not _count(user, "d", 86400, PER_DAY):
        raise AssistantError("You have asked a lot of questions already. Please try again a little later, or ask someone at the office.")


# ---- the AI service ---------------------------------------------------------------------------------------------------------------------------
def call_model(system, messages):
    """-> the model's text. Raises AssistantError when the service cannot be used."""
    body = json.dumps({"model": os.environ.get("ASSISTANT_MODEL", "").strip() or DEFAULT_MODEL, "max_tokens": 400, "system": system, "messages": messages}).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={"x-api-key": api_key(), "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:
        detail = _why(exc)
        log.warning("Assistant: the AI service could not be used (%s)", detail)
        raise AssistantError("The help button could not answer just now. Please try again in a moment.", detail=detail)
    return "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")


def parse_reply(text, pages):
    """The model's text -> (answer, [page dicts]). Only pages from this person's own list can come back."""
    by_id = {p["id"]: p for p in pages}
    answer, ids = text.strip(), []
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            answer = str(obj.get("answer", "")).strip() or answer
            ids = [i for i in obj.get("pages", []) if isinstance(i, str)]
        except ValueError:
            pass
    chosen, seen = [], set()
    for i in ids:
        if i in by_id and i not in seen:
            seen.add(i)
            chosen.append(by_id[i])
    return answer[:1200], chosen[:MAX_PAGES_SHOWN]


def clean_history(history):
    out = []
    for h in (history or [])[-MAX_HISTORY:]:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str) and h["content"].strip():
            out.append({"role": h["role"], "content": h["content"].strip()[:MAX_HISTORY_CHARS]})
    while out and out[0]["role"] != "user":                                   # the conversation must start with the person
        out.pop(0)
    return out


def ask(request, question, history=None):
    """-> {'answer': str, 'links': [{'title', 'where', 'url'}]}. Raises AssistantError with a sentence for the person."""
    question = (question or "").strip()
    if not question:
        raise AssistantError("Type what you are looking for.")
    if len(question) > MAX_QUESTION:
        raise AssistantError(f"Please keep it under {MAX_QUESTION} characters.")
    if not enabled():
        raise AssistantError("The help button is not switched on.")
    check_limits(request.user)
    pages = pages_for(request)
    system = SYSTEM + "\n\nPages this person can open:\n" + page_list_text(pages)
    messages = clean_history(history)
    if messages and messages[-1]["role"] == "user":                          # two person lines in a row: merge, the service wants them to alternate
        messages[-1]["content"] += "\n" + question
    else:
        messages.append({"role": "user", "content": question})
    answer, chosen = parse_reply(call_model(system, messages), pages)
    return {"answer": answer or "I could not find that. Please ask someone at the office.", "links": [{"title": p["title"], "where": p["where"], "url": p["url"]} for p in chosen]}
