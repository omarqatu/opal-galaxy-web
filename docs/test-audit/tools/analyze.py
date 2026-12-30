#!/usr/bin/env python3
"""Compute the audit's performance statistics from the raw run files.

Usage: analyze.py --runs <dir with base*.json, *.profile.json, *.cpu.csv> --data <data dir> --profile P1 [--second P2_reverse]

Reads  <data>/test-inventory.json and the raw run files.
Writes <data>/performance-summary.json and the ranking tables
       top-slowest-tests.csv, top-classes.csv, top-setup-operations.csv, top-shared-fixtures.csv,
       top-sql-statements.csv
All figures are sums of exclusive phase times recorded by audit_runner.py; nothing is counted twice.
"""
import argparse, collections, csv, glob, json, os, re, statistics

ap = argparse.ArgumentParser()
ap.add_argument("--runs", required=True); ap.add_argument("--data", required=True)
ap.add_argument("--profile", default="P1"); ap.add_argument("--second")
a = ap.parse_args()
P = json.load(open(os.path.join(a.runs, a.profile + ".profile.json")))
inv = json.load(open(os.path.join(a.data, "test-inventory.json"), encoding="utf-8"))["tests"]
BY_ID = {t["Fully qualified test identifier"]: t for t in inv}
TEST_PH = ["django_pre", "setUp", "body", "tearDown", "cleanups", "django_post"]
CLASS_PH = ["class_setup", "setUpTestData", "class_teardown"]
METRICS = ["sql_n", "sql_t", "hash_n", "hash_t", "pil_new_n", "pil_save_n", "pil_save_t", "pil_open_n", "rend_n", "rend_t",
           "fs_save_n", "fs_save_t", "fs_del_n", "thread_n", "net_n"]
r = lambda x, n=3: round(x, n)


def pct(sorted_values, q):
    if not sorted_values:
        return 0
    k = (len(sorted_values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


S = {"profile_run": a.profile}

# ---------------------------------------------------------------- unchanged baselines
base = []
for path in sorted(glob.glob(os.path.join(a.runs, "base*.json"))):
    j = json.load(open(path)); log = open(path[:-5] + ".log", errors="replace").read()
    m = re.search(r"Ran (\d+) tests? in ([\d.]+)s", log)
    dbs = re.search(r"Total database setup took ([\d.]+)s", log); dbt = re.search(r"Total database teardown took ([\d.]+)s", log)
    tot = re.search(r"Total run took ([\d.]+)s", log)
    verdict = "OK" if re.search(r"^OK", log, re.M) else "FAILED"
    files = open(path[:-5] + ".datafiles").read().split() if os.path.exists(path[:-5] + ".datafiles") else ["", ""]
    cpu = None
    if os.path.exists(path[:-5] + ".cpu.csv"):
        rows = list(csv.DictReader(open(path[:-5] + ".cpu.csv")))
        if rows:
            span = sum(float(x["interval_s"]) for x in rows)
            cpu = {"sampled_seconds": r(span, 0), "test_process_cpu_share": r(sum(float(x["test_cpu_s"]) for x in rows) / span),
                   "postgres_cpu_share": r(sum(float(x["postgres_cpu_s"]) for x in rows) / span),
                   "max_load1": max(float(x["load1"]) for x in rows), "min_mem_available_mb": min(int(x["mem_available_mb"]) for x in rows)}
    base.append({"label": os.path.basename(path)[:-5], "started_utc": j["started_utc"], "wall_s": j["wall_seconds"],
                 "tests": int(m.group(1)) if m else None, "unittest_s": float(m.group(2)) if m else None, "verdict": verdict,
                 "db_setup_s": float(dbs.group(1)) if dbs else None, "db_teardown_s": float(dbt.group(1)) if dbt else None,
                 "django_total_s": float(tot.group(1)) if tot else None, "user_cpu_s": j["child_user_cpu_seconds"],
                 "sys_cpu_s": j["child_sys_cpu_seconds"], "cpu_over_wall": j["child_cpu_over_wall"], "peak_rss_mb": j["child_peak_rss_mb"],
                 "block_out": j["block_out"], "block_in": j["block_in"], "data_dir_files_after": files[0], "data_dir_kb_after": files[1],
                 "sampled_cpu": cpu})
S["baseline_runs"] = base
walls = [b["unittest_s"] for b in base if b["unittest_s"]]
if walls:
    S["baseline_stats"] = {"n": len(walls), "mean_s": r(statistics.mean(walls)), "min_s": min(walls), "max_s": max(walls),
                           "stdev_s": r(statistics.pstdev(walls)), "cv_pct": r(100 * statistics.pstdev(walls) / statistics.mean(walls), 2),
                           "spread_pct": r(100 * (max(walls) - min(walls)) / statistics.mean(walls), 2)}

# ---------------------------------------------------------------- phase totals (profile run)
tot = collections.defaultdict(lambda: collections.defaultdict(float))
for key, phases in P["phases"].items():
    for ph, vals in phases.items():
        if ph in ("mem", "subtests"):
            continue
        for k, v in vals.items():
            tot[ph][k] += v
S["stages_s"] = {k: r(v) for k, v in P["stages"].items()}
S["total_wall_s"] = r(P["total_wall"])
run_suite = P["stages"]["run_suite"]
test_phase_sum = sum(tot[p]["t"] for p in TEST_PH)
class_phase_sum = sum(tot[p]["t"] for p in CLASS_PH)
runner_inner = P["phases"].get("<runner>", {}).get("run_suite", {}).get("t", 0.0)
S["phase_totals"] = {p: {k: r(v, 4) for k, v in tot[p].items()} for p in TEST_PH + CLASS_PH}
S["reconciliation"] = {"run_suite_stage_s": r(run_suite), "sum_test_phases_s": r(test_phase_sum), "sum_class_phases_s": r(class_phase_sum),
                       "runner_overhead_between_tests_s": r(runner_inner),
                       "unexplained_s": r(run_suite - test_phase_sum - class_phase_sum - runner_inner),
                       "note": "run_suite = test phases + class phases + runner time between tests; phases are exclusive"}
allm = {m: sum(tot[p][m] for p in tot) for m in METRICS}
S["sub_measurements_total"] = {k: r(v, 3) for k, v in allm.items()}
S["sub_measurements_by_phase"] = {m: {p: r(tot[p][m], 3) for p in TEST_PH + CLASS_PH if tot[p][m]} for m in ("hash_n", "hash_t", "sql_n", "sql_t", "pil_save_n", "pil_save_t", "rend_n", "rend_t", "fs_save_n", "fs_save_t")}
other = run_suite - allm["hash_t"] - allm["sql_t"] - allm["pil_save_t"] - allm["rend_t"] - allm["fs_save_t"]
S["bottleneck_attribution"] = {
    "basis": "share of the run_suite stage; rendition time includes its own image encodes and storage saves, so pil/fs inside renditions are subtracted below",
    "password_hashing_s": r(allm["hash_t"]), "password_hashing_pct": r(100 * allm["hash_t"] / run_suite, 1),
    "sql_roundtrips_s": r(allm["sql_t"]), "sql_roundtrips_pct": r(100 * allm["sql_t"] / run_suite, 1),
    "image_encode_s": r(allm["pil_save_t"]), "rendition_s": r(allm["rend_t"]), "storage_save_s": r(allm["fs_save_t"]),
    "media_upper_bound_pct": r(100 * (allm["pil_save_t"] + allm["rend_t"] + allm["fs_save_t"]) / run_suite, 1),
    "remaining_python_and_framework_s_lower_bound": r(other), "remaining_pct_lower_bound": r(100 * other / run_suite, 1),
    "mean_hash_ms": r(1000 * allm["hash_t"] / allm["hash_n"], 1) if allm["hash_n"] else None,
    "mean_sql_ms": r(1000 * allm["sql_t"] / allm["sql_n"], 3) if allm["sql_n"] else None,
}
S["sql_verbs"] = {k: {"n": v["n"], "t": r(v["t"])} for k, v in sorted(P.get("sql_verbs", {}).items(), key=lambda kv: -kv[1]["t"])}
S["peak_rss_mb"] = r(P["peak_rss_mb"], 1)
S["network_hosts_contacted"] = P.get("net_hosts", {})
S["outcomes"] = dict(collections.Counter(v[0] for v in P["outcome"].values()))
S["tests_run"] = len(P["order"])

# ---------------------------------------------------------------- distributions
d = sorted(t["Total duration"] for t in inv)
S["per_test_distribution_s"] = {"n": len(d), "sum": r(sum(d)), "mean": r(statistics.mean(d), 4), "median": r(statistics.median(d), 4),
                                "p90": r(pct(d, .90), 4), "p95": r(pct(d, .95), 4), "p99": r(pct(d, .99), 4), "max": r(d[-1], 4), "min": r(d[0], 4)}
desc = d[::-1]; cum, total = 0.0, sum(d); marks = {}
for n, v in enumerate(desc, 1):
    cum += v
    for share in (0.5, 0.8, 0.9):
        if share not in marks and cum >= share * total:
            marks[share] = n
S["pareto"] = {"tests_for_50pct_of_test_time": marks.get(0.5), "tests_for_80pct": marks.get(0.8), "tests_for_90pct": marks.get(0.9),
               "pct_of_tests_for_80pct": r(100 * marks.get(0.8, 0) / len(d), 1)}
buckets = [(0, .05), (.05, .1), (.1, .25), (.25, .5), (.5, 1), (1, 2), (2, 5), (5, 10), (10, 1e9)]
S["duration_histogram"] = [{"from_s": lo, "to_s": hi if hi < 1e9 else None, "tests": sum(lo <= x < hi for x in d), "seconds": r(sum(x for x in d if lo <= x < hi))} for lo, hi in buckets]


def breakdown(col):
    out = collections.defaultdict(lambda: [0, 0.0])
    for t in inv:
        key = t[col] if col != "Test category" else t[col].split(" [")[0]
        out[key][0] += 1; out[key][1] += t["Total duration"]
    return {k: {"tests": v[0], "pct_tests": r(100 * v[0] / len(inv), 1), "seconds": r(v[1]), "pct_seconds": r(100 * v[1] / total, 1)} for k, v in sorted(out.items(), key=lambda kv: -kv[1][0])}


S["by_kind"] = breakdown("TestCase kind"); S["by_level"] = breakdown("Test level"); S["by_primary_purpose"] = breakdown("Test category")
S["by_business_criticality"] = breakdown("Business criticality"); S["by_security_criticality"] = breakdown("Security criticality")
S["by_polarity"] = breakdown("Positive/negative/edge-case classification"); S["by_application"] = breakdown("Application")
S["by_functional_area"] = breakdown("Related application functionality"); S["by_parallel_class"] = breakdown("Parallel execution compatibility")
S["by_regression_value"] = breakdown("Regression protection value")
tags = collections.Counter(tag for t in inv for tag in t["Purpose tags"].split(", "))
S["purpose_tags_multi"] = dict(tags.most_common())
S["assertions"] = {"tests_without_any_assertion_call": sum(1 for t in inv if t["Own assertion calls"] + t["Helper assertion calls"] == 0),
                   "tests_with_exactly_one": sum(1 for t in inv if t["Own assertion calls"] + t["Helper assertion calls"] == 1),
                   "own_assertion_calls_total": sum(t["Own assertion calls"] for t in inv), "inherited_tests": sum(t["Inherited"] == "yes" for t in inv)}

# ---------------------------------------------------------------- rankings
def write(name, header, rows):
    with open(os.path.join(a.data, name), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(header); w.writerows(rows)


top = sorted(inv, key=lambda t: -t["Total duration"])[:100]
write("top-slowest-tests.csv", ["Rank", "Test ID", "Fully qualified test identifier", "Kind", "Total s", "Setup s", "Body s", "Teardown s", "SQL statements", "SQL s", "Hash calls", "Hash s", "Image encodes", "Renditions", "Threads", "Business criticality", "Source reference"],
      [[n + 1, t["Test ID"], t["Fully qualified test identifier"], t["TestCase kind"], t["Total duration"], t["Setup duration"], t["Test body duration"], t["Teardown duration"], t["Database query count"], t["Database query duration"], t["Hash calls"], t["Hash s"], t["Image encodes"], t["Renditions"], t["Threads started"], t["Business criticality"], t["Source reference"]] for n, t in enumerate(top)])
S["top100_share_pct"] = r(100 * sum(t["Total duration"] for t in top) / total, 1)

classes = list(csv.DictReader(open(os.path.join(a.data, "test-class-summary.csv"), encoding="utf-8")))
write("top-classes.csv", ["Rank"] + list(classes[0].keys()), [[n + 1] + list(c.values()) for n, c in enumerate(classes[:50])])

static_setup = collections.defaultdict(lambda: {"tests": 0, "t": 0.0, "hash_n": 0, "hash_t": 0.0, "sql_n": 0, "sql_t": 0.0, "pil": 0, "classes": set()})
for t in inv:
    key = t["Setup dependencies"].split("; ")[0] if ".setUp" in t["Setup dependencies"].split("; ")[0] else "(no setUp defined)"
    e = static_setup[key]; ph = P["phases"].get(t["Fully qualified test identifier"], {}).get("setUp", {})
    e["tests"] += 1; e["t"] += ph.get("t", 0); e["hash_n"] += ph.get("hash_n", 0); e["hash_t"] += ph.get("hash_t", 0)
    e["sql_n"] += ph.get("sql_n", 0); e["sql_t"] += ph.get("sql_t", 0); e["pil"] += ph.get("pil_save_n", 0); e["classes"].add(t["Test class"])
rank = sorted(static_setup.items(), key=lambda kv: -kv[1]["t"])[:30]
write("top-setup-operations.csv", ["Rank", "setUp chain entry point (most-derived setUp)", "Test classes", "Tests", "Total setUp s", "Mean setUp s per test", "PBKDF2 calls", "PBKDF2 s", "Share of setUp spent hashing %", "SQL statements", "SQL s", "Image encodes"],
      [[n + 1, k, len(v["classes"]), v["tests"], r(v["t"]), r(v["t"] / v["tests"], 4), int(v["hash_n"]), r(v["hash_t"]), r(100 * v["hash_t"] / v["t"], 1) if v["t"] else 0, int(v["sql_n"]), r(v["sql_t"]), int(v["pil"])] for n, (k, v) in enumerate(rank)])
S["setup_total_s"] = r(tot["setUp"]["t"])

fx = collections.defaultdict(lambda: {"classes": 0, "tests": 0, "t": 0.0, "hash_n": 0, "hash_t": 0.0, "sql_n": 0, "sql_t": 0.0})
for c in classes:
    key = c["setUpTestData defined in"].split("; ")[0] or "(framework class setup only)"
    ph = P["phases"].get("class:" + c["Class ID"], {})
    e = fx[key]; e["classes"] += 1; e["tests"] += int(c["Tests"])
    for p in CLASS_PH:
        e["t"] += ph.get(p, {}).get("t", 0); e["hash_n"] += ph.get(p, {}).get("hash_n", 0); e["hash_t"] += ph.get(p, {}).get("hash_t", 0)
        e["sql_n"] += ph.get(p, {}).get("sql_n", 0); e["sql_t"] += ph.get(p, {}).get("sql_t", 0)
rank = sorted(fx.items(), key=lambda kv: -kv[1]["t"])[:30]
write("top-shared-fixtures.csv", ["Rank", "Class fixture (most-derived setUpTestData)", "Classes that build it (fan-out)", "Tests served", "Total class-phase s (all builds)", "Mean s per build", "PBKDF2 calls", "PBKDF2 s", "SQL statements", "SQL s"],
      [[n + 1, k, v["classes"], v["tests"], r(v["t"]), r(v["t"] / v["classes"], 3), int(v["hash_n"]), r(v["hash_t"]), int(v["sql_n"]), r(v["sql_t"])] for n, (k, v) in enumerate(rank)])

write("top-sql-statements.csv", ["Rank", "Statement shape (first 300 characters, placeholders only)", "Executions", "Total s", "Mean ms"],
      [[n + 1, re.sub(r"\s+", " ", s["sql"]), s["n"], r(s["t"]), r(1000 * s["t"] / s["n"], 3)] for n, s in enumerate(P["sql_top"][:60])])
S["sql_distinct_shapes"] = P.get("sql_statements_distinct")

# ---------------------------------------------------------------- per-test variability between two profiled runs
if a.second and os.path.exists(os.path.join(a.runs, a.second + ".profile.json")):
    Q = json.load(open(os.path.join(a.runs, a.second + ".profile.json")))
    pairs = []
    for t in inv:
        i = t["Fully qualified test identifier"]
        x = sum(P["phases"].get(i, {}).get(p, {}).get("t", 0) for p in TEST_PH); y = sum(Q["phases"].get(i, {}).get(p, {}).get("t", 0) for p in TEST_PH)
        if x > 0 and y > 0:
            pairs.append((i, x, y))
    rel = sorted(abs(x - y) / ((x + y) / 2) for _, x, y in pairs if (x + y) / 2 >= 0.2)
    S["per_test_variability"] = {"second_run": a.second, "tests_compared": len(pairs), "tests_at_least_200ms": len(rel),
                                 "median_relative_difference_pct": r(100 * statistics.median(rel), 1) if rel else None,
                                 "p95_relative_difference_pct": r(100 * pct(rel, .95), 1) if rel else None,
                                 "sum_first_s": r(sum(x for _, x, _ in pairs)), "sum_second_s": r(sum(y for _, _, y in pairs)),
                                 "outcome_differences": sorted(i for i in P["outcome"] if Q["outcome"].get(i, ["?"])[0] != P["outcome"][i][0])[:50]}

json.dump(S, open(os.path.join(a.data, "performance-summary.json"), "w"), indent=1)
print(json.dumps({k: S[k] for k in ("baseline_stats", "reconciliation", "bottleneck_attribution", "per_test_distribution_s", "pareto") if k in S}, indent=1))
