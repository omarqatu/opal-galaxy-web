#!/usr/bin/env python3
"""Summarise every run recorded by timed_run.py in a directory into one CSV.

  collect_runs.py <runs dir> <out.csv>

For each <label>.json (+ <label>.log, optional <label>.profile.json) it records the command, wall time,
the "Ran N tests in X s" line, the verdict, failures/errors and — for --parallel runs — the worker count
Django reported.
"""
import csv, glob, json, os, re, sys

runs, out = sys.argv[1:3]
rows = []
for jf in sorted(glob.glob(os.path.join(runs, "*.json"))):
    label = os.path.basename(jf)[:-5]
    if label.endswith(".profile") or label in ("ctx", "static", "discovery", "isolation", "coverage"):
        continue
    j = json.load(open(jf))
    if "command" not in j:
        continue
    log = open(os.path.join(runs, label + ".log"), errors="replace").read() if os.path.exists(os.path.join(runs, label + ".log")) else ""
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", log)
    verdict = (re.findall(r"^(OK.*|FAILED.*)$", log, re.M) or [""])[-1]
    workers = re.search(r"Using (?:existing|shuffle seed.*?\n)?.*?(\d+) (?:parallel )?(?:test )?process", log)
    w2 = re.search(r"Found \d+ test\(s\)\.\n(?:.*\n)*?.*?(\d+) processes", log)
    clones = len(re.findall(r"Cloning test database", log))
    fails = re.findall(r"^(?:FAIL|ERROR): (\S+) \((\S+)\)", log, re.M)
    setup = re.search(r"Total database setup took ([\d.]+)s", log); td = re.search(r"Total database teardown took ([\d.]+)s", log)
    rows.append({"Label": label, "Command": " ".join(j["command"]), "Exit code": j["exit_code"], "Wall s": j["wall_seconds"],
                 "Tests": ran.group(1) if ran else "", "unittest reported s": ran.group(2) if ran else "", "Verdict": verdict,
                 "DB setup s": setup.group(1) if setup else "", "DB teardown s": td.group(1) if td else "",
                 "Test DB clones": clones, "Child user CPU s": j.get("child_user_cpu_seconds"), "Child sys CPU s": j.get("child_sys_cpu_seconds"),
                 "CPU over wall": j.get("child_cpu_over_wall"), "Peak RSS MB": j.get("child_peak_rss_mb"), "Started UTC": j.get("started_utc"),
                 "Failures and errors": len(fails), "First failures": "; ".join(sorted({f[1] for f in fails})[:5]),
                 "Pickle error seen": "yes" if "cannot pickle" in log or "tblib" in log else "no"})
with open(out, "w", newline="") as fh:
    w = csv.DictWriter(fh, list(rows[0])); w.writeheader(); w.writerows(rows)
for r in rows:
    print(r["Label"], r["Wall s"], r["Tests"], r["unittest reported s"], r["Verdict"], r["Test DB clones"], r["Failures and errors"])
