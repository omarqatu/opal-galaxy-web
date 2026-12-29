#!/usr/bin/env python3
"""Sample CPU time of the test process and of PostgreSQL backends while a test run is in progress.

Usage: cpu_sampler.py <out.csv> <interval seconds> <stop file>

Every interval it reads /proc/<pid>/stat for every process whose command is `postgres` or whose
command line contains `manage.py test`, and writes the CPU seconds each group consumed since the
previous sample, plus the 1-minute load average and MemAvailable. Runs until <stop file> exists.
A backend that exits between two samples loses at most one interval of its CPU time.
"""
import csv, os, sys, time

out, interval, stop = sys.argv[1], float(sys.argv[2]), sys.argv[3]
HZ = os.sysconf("SC_CLK_TCK")


def snapshot():
    snap = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace")
            stat = open(f"/proc/{pid}/stat").read()
        except OSError:
            continue
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        group = "postgres" if comm == "postgres" else ("test" if "manage.py test" in cmd and comm.startswith("python") else None)
        if group:
            snap[pid] = (group, (int(fields[11]) + int(fields[12])) / HZ)
    return snap


prev, t_prev = snapshot(), time.time()
with open(out, "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["elapsed_s", "interval_s", "test_cpu_s", "postgres_cpu_s", "load1", "mem_available_mb"])
    t0 = t_prev
    while not os.path.exists(stop):
        time.sleep(interval)
        cur, now = snapshot(), time.time()
        used = {"test": 0.0, "postgres": 0.0}
        for pid, (group, cpu) in cur.items():
            used[group] += cpu - prev.get(pid, (group, 0.0))[1] if pid in prev else cpu
        mem = next(int(l.split()[1]) // 1024 for l in open("/proc/meminfo") if l.startswith("MemAvailable"))
        w.writerow([round(now - t0, 1), round(now - t_prev, 1), round(used["test"], 2), round(used["postgres"], 2),
                    open("/proc/loadavg").read().split()[0], mem])
        fh.flush()
        prev, t_prev = cur, now
