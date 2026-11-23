"""
Shared access to Anthropic's API (Claude), used by every text-generation feature in Topside: the help button
(core/assistant.py), the lead writing helper (core/ai_assist.py), call summaries and marketing captions
(core/voice.py's chat() and summarize_call(), used by core/calls.py and core/marketing.py).

Turn on with ANTHROPIC_API_KEY (Render > Environment; never paste keys into chat or the code). ASSISTANT_MODEL
picks another model for all of the above; without it they use DEFAULT_MODEL. This is text only: voice-to-text
(TRANSCRIBE_API_KEY, core/voice.py) is a separate speech service, since Claude does not take audio here.
"""
import json
import os
import urllib.error
import urllib.request

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"


class ClaudeError(Exception):
    """Something to tell the person in words. `detail` is the technical reason: safe for an owner/log, not for everyone. `retry` means trying again shortly may work."""

    def __init__(self, message, detail="", retry=False):
        super().__init__(message)
        self.detail = detail
        self.retry = retry


def api_key():
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def configured():
    return bool(api_key())


def model():
    return os.environ.get("ASSISTANT_MODEL", "").strip() or DEFAULT_MODEL


def _why(exc):
    """What went wrong, in a short line with no secrets."""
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


def _request(payload, timeout=25):
    """One POST to the Messages API. Returns the parsed JSON. Swapped out in tests."""
    req = urllib.request.Request(API_URL, data=json.dumps(payload).encode(), method="POST",
                                  headers={"x-api-key": api_key(), "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def call(system, messages, max_tokens=400, temperature=None, timeout=25):
    """messages: [{'role': 'user'|'assistant', 'content': str}, ...], alternating and starting with 'user'.
    -> the reply text. Raises ClaudeError when the service cannot be used."""
    if not configured():
        raise ClaudeError("Claude is not set up on this server (ANTHROPIC_API_KEY is missing).")
    payload = {"model": model(), "max_tokens": max_tokens, "system": system, "messages": messages}
    if temperature is not None:
        payload["temperature"] = temperature
    try:
        data = _request(payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = _why(exc)
        if exc.code in (401, 403):
            raise ClaudeError("The AI service refused the key. Check ANTHROPIC_API_KEY on the server.", detail=detail) from exc
        if exc.code == 429:
            raise ClaudeError("The AI service is busy. Please try again in a moment.", detail=detail, retry=True) from exc
        if exc.code in (400, 413, 415):
            raise ClaudeError("The AI service could not read that request.", detail=detail) from exc
        raise ClaudeError("The AI service had a problem. Please try again in a moment.", detail=detail, retry=True) from exc
    except Exception as exc:
        raise ClaudeError("Could not reach the AI service. Please try again in a moment.", detail=_why(exc), retry=True) from exc
    return "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
