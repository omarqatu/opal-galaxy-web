#!/usr/bin/env python3
"""Build data/coverage-matrix.csv from a coverage.py JSON report, the per-test context map
(coverage_contexts.py map) and the test inventory.

  build_coverage_matrix.py <coverage.json> <ctx.json> <data dir>

Two row types in one file:
  Source file      one row per application source file: statement and branch coverage plus how many
                   tests and functional areas execute it.
  Functional area  one row per functional area: tests by level, polarity, criticality and time.
"""
import collections, csv, json, os, sys

cov = json.load(open(sys.argv[1])); ctx = json.load(open(sys.argv[2])); data = sys.argv[3]
inv = list(csv.DictReader(open(os.path.join(data, "test-inventory.csv"))))
by_fq = {t["Fully qualified test identifier"]: t for t in inv}
tests_by_file = collections.defaultdict(set); areas_by_file = collections.defaultdict(collections.Counter)
for fq, files in ctx.items():
    t = by_fq.get(fq)
    if not t:
        continue
    for f, n in files:
        tests_by_file[f].add(fq); areas_by_file[f][t["Functional area ID"]] += 1

COLS = ["Row type", "Key", "Name", "Statements", "Missing statements", "Statement coverage %", "Branches",
        "Missing branches", "Partial branches", "Branch coverage %", "Tests executing it (measured)",
        "Functional areas executing it", "Main functional area", "Tests", "Unit", "Component", "Integration",
        "System", "Positive", "Negative", "Edge", "P0", "P1", "P2", "P3", "Security Critical", "Security High",
        "Total duration s", "Assertion-free tests", "Single-assertion tests", "Evidence"]
rows = []
for f, d in sorted(cov["files"].items()):
    s = d["summary"]
    if s["num_statements"] == 0 or "/tests/" in f or os.path.basename(f).startswith("test"):
        continue
    nb = s.get("num_branches", 0)
    rows.append({"Row type": "Source file", "Key": f, "Name": f, "Statements": s["num_statements"],
                 "Missing statements": s["missing_lines"],
                 "Statement coverage %": round(100 * s["covered_lines"] / s["num_statements"], 1),
                 "Branches": nb, "Missing branches": s.get("missing_branches", 0),
                 "Partial branches": s.get("num_partial_branches", 0),
                 "Branch coverage %": round(100 * s["covered_branches"] / nb, 1) if nb else "",
                 "Tests executing it (measured)": len(tests_by_file.get(f, ())),
                 "Functional areas executing it": len(areas_by_file.get(f, ())),
                 "Main functional area": (areas_by_file[f].most_common(1)[0][0] if areas_by_file.get(f) else ""),
                 "Evidence": "MEASURED coverage.py branch run on PostgreSQL 17 (run COV)"})
areas = collections.defaultdict(list)
for t in inv:
    areas[t["Functional area ID"]].append(t)
for a, ts in sorted(areas.items()):
    c = lambda col, v: sum(1 for t in ts if t[col] == v)
    asserts = [int(t["Own assertion calls"] or 0) + int(t["Helper assertion calls"] or 0) for t in ts]
    rows.append({"Row type": "Functional area", "Key": a, "Name": ts[0]["Related application functionality"],
                 "Tests": len(ts), "Unit": c("Test level", "Unit"), "Component": c("Test level", "Component"),
                 "Integration": c("Test level", "Integration"), "System": c("Test level", "System"),
                 "Positive": c("Positive/negative/edge-case classification", "Positive"),
                 "Negative": c("Positive/negative/edge-case classification", "Negative"),
                 "Edge": c("Positive/negative/edge-case classification", "Edge case"),
                 "P0": c("Business criticality", "P0"), "P1": c("Business criticality", "P1"),
                 "P2": c("Business criticality", "P2"), "P3": c("Business criticality", "P3"),
                 "Security Critical": c("Security criticality", "Critical"), "Security High": c("Security criticality", "High"),
                 "Total duration s": round(sum(float(t["Total duration"] or 0) for t in ts), 1),
                 "Assertion-free tests": sum(1 for n in asserts if n == 0),
                 "Single-assertion tests": sum(1 for n in asserts if n == 1),
                 "Evidence": "VERIFIED static inventory + MEASURED profile run P1"})
with open(os.path.join(data, "coverage-matrix.csv"), "w", newline="") as fh:
    w = csv.DictWriter(fh, COLS); w.writeheader(); w.writerows(rows)
t = cov["totals"]
print(len(rows), "rows; statements", t["num_statements"], "covered", t["covered_lines"], "branches", t["num_branches"], "covered", t["covered_branches"])
