#!/usr/bin/env python3
"""Run a command, record wall-clock, child CPU time and peak RSS as JSON.

Usage: timed_run.py <out.json> <log file> -- <command...>
Used by the audit for every whole-suite measurement so that all runs are captured identically.
"""
import json, resource, subprocess, sys, time, datetime

out, log = sys.argv[1], sys.argv[2]
cmd = sys.argv[sys.argv.index("--") + 1:]
start = datetime.datetime.now(datetime.timezone.utc).isoformat()
t0 = time.perf_counter()
with open(log, "wb") as fh:
    rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)
wall = time.perf_counter() - t0
ru = resource.getrusage(resource.RUSAGE_CHILDREN)
json.dump({
    "command": cmd, "started_utc": start, "exit_code": rc, "wall_seconds": round(wall, 3),
    "child_user_cpu_seconds": round(ru.ru_utime, 3), "child_sys_cpu_seconds": round(ru.ru_stime, 3),
    "child_cpu_over_wall": round((ru.ru_utime + ru.ru_stime) / wall, 3),
    "child_peak_rss_mb": round(ru.ru_maxrss / 1024, 1),
    "block_in": ru.ru_inblock, "block_out": ru.ru_oublock,
    "voluntary_ctx_switches": ru.ru_nvcsw, "involuntary_ctx_switches": ru.ru_nivcsw,
}, open(out, "w"), indent=1)
sys.exit(rc)
