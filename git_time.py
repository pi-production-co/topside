"""
Summarize the git history: first and last commit, days worked, commits per day,
and a rough estimate of active hours.

Run it from the project folder (the one with .git in it):
    python git_time.py

The hours are only an estimate. Commits that are less than GAP_HOURS apart are treated as one
work session, and each session gets CREDIT_MIN extra minutes for the work before its first commit.
Change the two numbers below if the estimate feels too high or low.
"""
import subprocess
import sys
from collections import OrderedDict
from datetime import datetime, timedelta

GAP_HOURS = 2.0     # a gap longer than this starts a new work session
CREDIT_MIN = 30     # minutes credited before each session's first commit


def commits():
    out = subprocess.run(["git", "log", "--pretty=format:%aI|%s"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("git failed. Run this from the project folder (the one that contains .git).\n" + out.stderr)
    rows = []
    for line in out.stdout.splitlines():
        when, _, msg = line.partition("|")
        rows.append((datetime.fromisoformat(when).astimezone().replace(tzinfo=None), msg))  # your computer's local time
    return sorted(rows)


def main():
    rows = commits()
    if not rows:
        sys.exit("No commits found.")
    times = [t for t, _ in rows]

    sessions, start, prev = [], times[0], times[0]
    for t in times[1:]:
        if t - prev > timedelta(hours=GAP_HOURS):
            sessions.append((start, prev))
            start = t
        prev = t
    sessions.append((start, prev))

    total = sum(((e - s) + timedelta(minutes=CREDIT_MIN) for s, e in sessions), timedelta())

    days = OrderedDict()
    for t, _ in rows:
        days[t.date()] = days.get(t.date(), 0) + 1
    day_hours = {}
    for s, e in sessions:
        day_hours[s.date()] = day_hours.get(s.date(), timedelta()) + (e - s) + timedelta(minutes=CREDIT_MIN)

    print(f"First commit : {times[0]:%a %b %d, %Y %I:%M %p}")
    print(f"Last commit  : {times[-1]:%a %b %d, %Y %I:%M %p}")
    print(f"Calendar span: {(times[-1].date() - times[0].date()).days + 1} days")
    print(f"Days with commits: {len(days)}")
    print(f"Total commits: {len(rows)}")
    print(f"Work sessions: {len(sessions)}")
    print(f"Estimated active time: about {total.total_seconds() / 3600:.0f} hours "
          f"(sessions split at {GAP_HOURS:g}h gaps, +{CREDIT_MIN} min per session)")
    print()
    print("Day                 commits   est. hours")
    for d, n in days.items():
        print(f"{d:%a %b %d, %Y}   {n:7d}   {day_hours.get(d, timedelta()).total_seconds() / 3600:9.1f}")


if __name__ == "__main__":
    main()
