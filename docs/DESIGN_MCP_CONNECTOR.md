# Design: A read-only Claude connector (MCP) for Topside (version 1)

Status: **idea stage, nothing built.** Written after reading the existing Claude work (`core/assistant.py`, the help button; `core/claude.py`, r350's shared Anthropic client), the existing read-only API and its key model (`core/api.py`, `core/api_views.py`, `models.ApiKey`), and the permission checks the real pages already use (`core/roles.py`, `margin_views.py`, `my_work.py`, `claim_views.py`).

## What you told me, and what it changes

| Your answer | Effect on the design |
|---|---|
| Office staff already have their own Topside logins **and** their own Claude logins | **Personal tokens, not one shared company key.** Each person connects their own Claude account to their own Topside login (section 4), the same way they already sign in to each separately |
| It's a company (Team) Claude plan, with leadership the heaviest users | Leadership's own logins (Owner, Office, or the accounting roles) are the ones who'd reach for cost and profit tools, so those tools must enforce the real permission checks those pages already use - not a looser, admin-picked list |
| This is read, not write, for now | v1 has no tools that change anything in Topside. See section 7 |

## 1. Goal

A staff member, inside their own Claude conversation, can ask things like "what invoices are overdue", "which claims need a call this week", or "how's the Hayes job doing" and get an answer built from live Topside data - without opening the app. Claude sees exactly what that person's own Topside login could see on the matching page, nothing more.

**Not in v1:** writing anything back to Topside (a note, a stage change, a sent reminder); the one-click "Connect" OAuth flow (section 5 explains why); anything beyond the handful of tools in section 6.

## 2. What already exists, and gets reused

| Piece | Where | Reused for |
|---|---|---|
| A shared Anthropic client, so Topside already "speaks Claude" | `core/claude.py` (r350) | Nothing directly - the connector runs the other direction (Claude calling Topside), but it's the same vendor relationship and the same `ANTHROPIC_API_KEY` story people already understand |
| Hashed, shown-once tokens; a prefix to tell them apart; a rate-limit window; `last_used_at` | `models.ApiKey`, `core/api.py` (`_hash`, `authenticate`) | The shape of the new token model (section 5), **not** its scopes - see below |
| Read-only JSON resources, pagination, money in cents, plain-sentence errors | `core/api.py`, `core/api_views.py` | The style every tool's output follows |
| Per-request, per-login permission checks (`request.user.has_perm(...)`) that the real pages already enforce | `core/roles.py`, `margin_views.py`, `claim_views.py`, `my_work.py` | Exactly reused, unchanged, by every tool in section 6 |
| "Which jobs are mine" (sales rep or PM on the job) | `my_work.py` (`mine`, `sees_my_work`) | The `my_open_jobs` tool |
| The help button's "never show more than this login may see" discipline | `core/assistant.py` | The whole design's guiding example - it already proves the pattern works in this app |

**Why not just reuse `ApiKey`?** Its scopes (`jobs`, `customers`, `estimates`, `invoices`, `schedule`) are a flat list an owner picks once, the same for every request that key makes - fine for a Zapier integration one owner sets up, wrong here. A Sales login's Claude connection must never see margin even if nobody remembered to leave "invoices" off a scope list; a Dispatcher's must never see money at all. The fix is to check the *real* permission on every call, the same function the page itself calls, so there is exactly one place role rules live.

## 3. How it will work for a staff member

1. An owner turns the feature on once (a setting, like the existing `CallSettings` toggles) and it appears for every login.
2. Each person opens **Setup > Connect Claude** (sits next to the existing Setup > API access, but is self-service - no owner needed per person) and presses **Create a token**. They see it once, and are told to paste it into Claude's custom-connector settings and never share it.
3. In Claude, they add Topside as a custom connector with that token. From then on they can just ask.
4. Claude calls a tool (section 6); Topside checks the token, finds the person it belongs to, checks that person's real permissions, and answers - or says plainly why it can't ("Your login can't see invoices.").
5. **Setup > Connect Claude** also lists each person's own token (name, created, last used) with a **Revoke** button - for themselves, and for an owner, for anyone (someone leaving, a lost laptop).

## 4. Why not the real OAuth "Connect" flow, yet

Claude's custom connectors can drive a proper OAuth authorize/token dance so a person just presses **Connect** and signs in - no copy-pasting a token. That is the nicer long-term shape, and worth doing once this is proven useful, but it means Topside running a small OAuth2 authorization server (`django-oauth-toolkit` or similar): authorization and token endpoints, redirect-URI checks, refresh tokens, a consent screen. That is real, separate work, and it is the kind of thing worth its own design pass rather than folding into v1. The personal-token version in section 5 gives the same *result* (each person's own login, their own permissions) for a few evenings of work instead of that.

## 5. The token

**New model, not a reuse of `ApiKey`:**

```
McpToken
  user          FK to the Topside login this token speaks for (never null, never shared)
  prefix        first characters, to tell tokens apart (like ApiKey.prefix)
  token_hash    SHA-256, unique (like ApiKey.key_hash) - the token itself is never stored
  active        bool; a Revoke button sets this False, nothing is deleted
  created_at, last_used_at
  window_start, window_count   same per-minute rate limit as ApiKey
```

No `scopes` field - on purpose. What a token may do is never more or less than what `token.user.has_perm(...)` says right now, so turning off someone's role in Topside turns off their connector in the same instant, with nothing extra to remember.

Sent the same way as the existing API: `Authorization: Bearer mcp_...` (a different prefix from `tsk_`, so a token is never confused with the other API's). Same hashing, same shown-once rule, same per-minute rate limit mechanics as `core/api.py`.

**One person, one token at a time to start** (creating a new one retires the old) - simplest to reason about; "a few tokens per person, named" is an easy later addition if someone wants one token per device.

## 6. Tools for v1

Every tool takes no job-costing shortcuts: it calls the same functions, with the same permission checks, that the matching page already uses. A tool that the caller's login isn't allowed to use says so in plain words, the same as the page would.

| Tool | Returns | Gated the same way as | Source reused |
|---|---|---|---|
| `my_open_jobs` | The caller's own open jobs (as sales rep or PM), with stage, price, next visit | `my_work.py`'s own page | `my_work.mine`, `my_work.sees_my_work` |
| `job_lookup(job_number_or_customer)` | One job's overview - stage, dates, upcoming visits, recent notes; money only if the caller's login can see invoices | the job overview page | `job_overview.py` |
| `overdue_invoices()` | Unpaid, overdue invoices, most overdue first | Billing > Unpaid invoices | `invoices.py` |
| `estimates_awaiting_answer(quiet_days)` | Sent estimates with no answer for N+ days | Estimate follow-ups | `followups.due` |
| `claims_needing_followup()` | Insurance claims with a follow-up due or gone quiet | the claim tracker | `claims.py`, `claim_views.can_see` |
| `job_profit_summary(period)` | Totals and by-job-type breakdown for finished jobs in a period | Sales & money > Job profit, same "must see invoices, time entries, and materials" gate | `margin_report.py`, `margin_views.py` |

Each tool's result is the same JSON shapes `core/api.py` already uses where the data overlaps (money in cents, dates as plain strings) - one less thing to design from scratch.

## 7. What is deliberately not in v1

- **No writes.** No new note, no stage change, no reminder sent, nothing. If leadership wants "tell Claude to log this call" later, that is its own design (and its own confirmation step - a tool that changes something needs the same "are you sure" discipline a person gets in the app).
- **No raw query access.** Purpose-built tools only, each returning a fixed shape - never "run this filter against the database," which would make the permission story impossible to reason about.
- **No data a role couldn't already see.** The connector only ever narrows what a page already shows that person; it is never a second, wider door into the same data.
- **Nothing is stored about what was asked.** Same as the help button: Topside keeps no log of questions, only that a token was used and when (`last_used_at`), for the Connect Claude page and for spotting a token that should be revoked.

## 8. Safety and rollout

- One owner-level switch turns the whole feature on or off (`CRM_MCP=1`, or a `CallSettings`-style toggle - to decide); off by default, like the help button needing `ANTHROPIC_API_KEY` and the writing helper needing its own box ticked.
- A token speaks for exactly one login and inherits exactly that login's permissions, rechecked on every call - never cached, never a separate scope to drift out of sync.
- Same rate limit shape as the existing API (requests/minute per token, 429 with a wait).
- A revoked or deactivated login's token stops working the moment the login itself would (same permission check, same instant).
- Nothing here changes `core/api.py` or `ApiKey` - this is a second, separate door, for a different audience (every staff member, for themselves) with a different shape (one permission-checked tool call, not a scope list).

**Stages**

| Stage | What |
|---|---|
| **1** | Everything above: `McpToken`, Setup > Connect Claude, the six tools, tests, this doc |
| 2 | The real OAuth "Connect" flow (section 4), so there's no token to copy-paste |
| 3 | Writes, each with its own confirmation step and its own design pass - likely starting with something low-risk like "log a call note" |
| 4 | More tools, as leadership asks for them (weekly executive summary numbers on demand? a specific report?) |

## 9. Tests

Modeled on the existing API's tests: a token with no permission gets a plain refusal, not an error page; a revoked or rate-limited token is refused the same way `ApiKey` is; each tool returns exactly what the matching page's own permission check would allow (built by reusing those pages' own test fixtures - a Sales login, an Office login, a Crew login - and asserting each tool's output matches what that login's page shows); the token itself is never recoverable once shown; the per-minute limit behaves like `core/api.py`'s.

## 10. Still open

1. ~~Is a Team/Enterprise Claude plan's "custom connector" feature actually available on the account leadership has?~~ **Checked.** The feature exists on the work account (`claude.ai/customize/connectors`) - several built-in connectors (Microsoft 365, Google Drive, Meetings, Zapier) are already connected there - but **"Add custom connector" is greyed out and does nothing when clicked**, unlike on a personal account where the same menu item opens a working "Name + MCP server URL" dialog. That is almost certainly a workspace-level admin setting (Claude for Work has an org-wide toggle for allowing custom/unapproved connectors), not a plan-tier limit, so it needs the same kind of leadership sign-off as connecting Microsoft 365/Outlook for sales - worth raising in the same conversation rather than a separate one. Nothing in this design changes if that approval takes a while; it only blocks the "person pastes an MCP server URL into Claude" half of section 3, not building Topside's side of it.
2. **Who may use Setup > Connect Claude** - every login, or only the roles that already see something worth asking about (Owner, Office, Sales, PM, the accounting roles)? Crew and laborers have no page this would help with anyway, so probably the same people who already see a "My work" or "Job profit" link.
3. **Tool names and phrasing** - Claude picks a tool from its name and description, so wording matters more here than in a REST API. Worth a short trial with real questions people would actually ask before locking the six names in section 6.
