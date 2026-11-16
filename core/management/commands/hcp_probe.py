"""Read-only look at how the Housecall Pro API hands over attachments, before any import is built.

    PowerShell:  $env:HCP_API_KEY = "your-key"
                 python manage.py hcp_probe

It sends only GET requests, never changes anything in Housecall Pro or Topside, and prints field NAMES, counts, status codes and file types only
(no names, addresses, links or file contents). The key is read from the environment and is never printed or stored.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from django.core.management.base import BaseCommand, CommandError

BASE = "https://api.housecallpro.com"


def fetch(url, key=None, byte_range=False):
    """-> (status, body bytes or b'', content type, error text). Only GET."""
    headers = {"Accept": "application/json, */*", "User-Agent": "Topside-probe"}
    if key:
        headers["Authorization"] = f"Token {key}"
    if byte_range:
        headers["Range"] = "bytes=0-0"              # we only want to know that it is a file, not to download it
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return r.status, r.read(2_000_000), r.headers.get("Content-Type", ""), ""
    except urllib.error.HTTPError as e:
        return e.code, b"", "", (e.read().decode("utf-8", "replace")[:200] if "json" in (e.headers.get("Content-Type", "")) else "")
    except Exception as e:
        return type(e).__name__, b"", "", ""


def get(path, key):
    st, body, _ct, msg = fetch(BASE + path, key)
    try:
        return st, json.loads(body.decode("utf-8", "replace") or "null"), msg
    except ValueError:
        return st, None, msg


def shape(value, depth=0):
    """Field names and kinds, never values. A text value that looks like a web link is marked as one."""
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) if depth < 2 else type(v).__name__ for k, v in value.items()}
    if isinstance(value, list):
        return [f"{len(value)} item(s)"] + ([shape(value[0], depth + 1)] if value and depth < 2 else [])
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return "str (a web link)"
    return type(value).__name__


def links(value):
    """Every web link inside an attachment record: [(field name, link)]."""
    return [(k, v) for k, v in value.items() if isinstance(v, str) and v.startswith(("http://", "https://"))] if isinstance(value, dict) else []


class Command(BaseCommand):
    help = "Read-only: show how the Housecall Pro API lists attachments on jobs and customers (field names only)."

    def handle(self, *args, **opts):
        key = os.environ.get("HCP_API_KEY", "").strip()
        if not key:
            raise CommandError("Set HCP_API_KEY in this window first (PowerShell: $env:HCP_API_KEY = \"your-key\"), then run this again.")
        out = self.stdout.write
        for name in ("jobs", "customers"):
            st, data, msg = get(f"/{name}?page_size=50&expand[]=attachments", key)
            rows = (data or {}).get(name) or []
            with_files = [r for r in rows if r.get("attachments")]
            out(f"\n/{name}?page_size=50&expand[]=attachments  ->  {st}   {len(rows)} read, {len(with_files)} with attachments" + (f"   message: {msg}" if msg else ""))
            if isinstance(data, dict):
                out(f"  paging: page {data.get('page')} of {data.get('total_pages')}, {data.get('total_items')} {name} in all")
            if not with_files:
                continue
            counts = sorted(len(r["attachments"]) for r in with_files)
            out(f"  attachments per {name[:-1]} (those that have any): smallest {counts[0]}, middle {counts[len(counts) // 2]}, largest {counts[-1]}")
            sample = with_files[0]["attachments"]
            out("  attachments field is a " + type(sample).__name__ + ": " + json.dumps(shape(sample))[:1500])
            first = sample[0] if isinstance(sample, list) and sample else None
            for field, link in links(first):
                host = urllib.parse.urlparse(link).netloc
                for label, k in (("without the key", None), ("with the key", key)):
                    st2, body, ctype, _m = fetch(link, k, byte_range=True)
                    out(f"  link field '{field}' ({host}) {label}  ->  {st2}   file type: {ctype or 'unknown'}")
        out("\nDone. Nothing was changed. Send me this output (it holds no names, links or file contents).")
