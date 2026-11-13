"""Date and time text that works the same on Windows and Linux.
strftime's "%-d" and "%-I" (no leading zero) only exist on Linux and crash on Windows, so build the pieces by hand."""


def md(d):
    """Oct 7"""
    return f"{d:%b} {d.day}"


def md_long(d):
    """Tuesday, Oct 7 style: weekday name first."""
    return f"{d:%A}, {d:%b} {d.day}"


def clock(d):
    """3:05 PM"""
    return f"{d.hour % 12 or 12}:{d:%M} {d:%p}"


def md_clock(d):
    """Oct 7, 3:05 PM"""
    return f"{md(d)}, {clock(d)}"


def mdy_clock(d):
    """Oct 7, 2026 3:05 PM"""
    return f"{md(d)}, {d.year} {clock(d)}"
