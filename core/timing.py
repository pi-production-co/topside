"""Owner-only page timing: add ?timing=1 to a page that is wrapped with `profiled` to see where its time goes.

Shows total seconds, how much of that was the database, how many queries ran, the slowest queries, and the slowest bits of code.
Only a superuser gets the report; everyone else gets the normal page.
"""
import cProfile
import io
import pstats
import re
import time
from functools import wraps

from django.db import connection
from django.http import HttpResponse

WS = re.compile(r"\s+")


def profiled(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not (request.GET.get("timing") and request.user.is_authenticated and request.user.is_superuser):
            return view(request, *args, **kwargs)
        queries = []

        def watch(execute, sql, params, many, context):
            t = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                queries.append((time.perf_counter() - t, sql))

        prof = cProfile.Profile()
        start = time.perf_counter()
        with connection.execute_wrapper(watch):
            prof.enable()
            try:
                response = view(request, *args, **kwargs)
                if hasattr(response, "render") and callable(response.render):
                    response.render()
            finally:
                prof.disable()
        total = time.perf_counter() - start
        db = sum(q[0] for q in queries)
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("cumulative").print_stats(45)
        code = [ln[:190] for ln in out.getvalue().splitlines() if "/core/" in ln or "templates" in ln][:22]
        slow = sorted(queries, key=lambda q: -q[0])[:10]
        lines = [f"Total {total:.2f}s   database {db:.2f}s in {len(queries)} queries   everything else {total - db:.2f}s", "", "Slowest queries:"]
        lines += ["  %.3fs  %s" % (t, WS.sub(" ", sql)[:200]) for t, sql in slow]
        lines += ["", "Slowest code (cumulative seconds, file:line(function)):"] + ["  " + ln.strip() for ln in code]
        return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
    return wrapper
