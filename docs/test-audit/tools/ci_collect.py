#!/usr/bin/env python3
"""Collect GitHub Actions history for the audit (read-only REST calls through the `gh` CLI).

Usage: ci_collect.py <owner/repo> <work dir> <out.csv> [number of most recent runs to fetch logs for]

Writes one CSV row per workflow run.  Step durations come from the jobs API; the test count,
unittest's own "Ran N tests in S s", the runner image and the resolved dependency versions come
from the test job's log.  Raw logs stay in the work dir and are NOT committed.
"""
import csv, datetime, json, os, re, subprocess, sys

repo, work, out = sys.argv[1:4]
depth = int(sys.argv[4]) if len(sys.argv) > 4 else 40
os.makedirs(work, exist_ok=True)


def gh(path, dest, binary=False):
    if not os.path.exists(dest) or os.path.getsize(dest) == 0:
        with open(dest, "wb") as fh:
            subprocess.call(["gh", "api", path], stdout=fh, stderr=subprocess.DEVNULL)
    return dest


def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def secs(a, b):
    return round((ts(b) - ts(a)).total_seconds(), 1) if a and b else ""


runs = []
for page in (1, 2, 3):
    data = json.load(open(gh(f"repos/{repo}/actions/runs?per_page=100&page={page}", f"{work}/runs{page}.json")))
    runs += data.get("workflow_runs", [])
    if len(data.get("workflow_runs", [])) < 100:
        break
runs.sort(key=lambda r: -r["run_number"])
rows = []
for i, r in enumerate(runs):
    row = {
        "run_number": r["run_number"], "url": r["html_url"], "created_utc": r["created_at"], "commit_sha": r["head_sha"],
        "trigger": r["event"], "branch": r["head_branch"], "result": r["conclusion"], "run_attempt": r["run_attempt"],
        "total_workflow_s": secs(r["run_started_at"], r["updated_at"]),
    }
    if i < depth:
        jobs = json.load(open(gh(f"repos/{repo}/actions/runs/{r['id']}/jobs", f"{work}/jobs{r['run_number']}.json"))).get("jobs", [])
        for job in jobs:
            name = job["name"]
            row[f"{name}_queue_s"] = secs(job["created_at"], job["started_at"])
            row[f"{name}_job_s"] = secs(job["started_at"], job["completed_at"])
            row["runner_labels"] = ",".join(job.get("labels", []))
            if name == "test":
                for st in job["steps"]:
                    key = {"Set up job": "setup_job_s", "Initialize containers": "postgres_init_s",
                           "Run actions/checkout@v4": "checkout_s", "Run actions/setup-python@v5": "setup_python_s",
                           "Run pip install -r requirements.txt": "pip_install_s",
                           "Run python manage.py makemigrations --check --dry-run": "migration_check_s",
                           "Run python manage.py test --noinput": "test_step_s"}.get(st["name"])
                    if key:
                        row[key] = secs(st["started_at"], st["completed_at"])
                log = open(gh(f"repos/{repo}/actions/jobs/{job['id']}/logs", f"{work}/log{r['run_number']}.txt"),
                           encoding="utf-8", errors="replace").read()
                m = re.search(r"Ran (\d+) tests? in ([\d.]+)s", log)
                if m:
                    row["test_count"], row["unittest_reported_s"] = int(m.group(1)), float(m.group(2))
                m = re.search(r"Found (\d+) test", log)
                if m:
                    row["tests_found"] = int(m.group(1))
                m = re.search(r"Runner Image\s*\n\S+ Image: (\S+)\s*\n\S+ Version: (\S+)", log)
                if m:
                    row["runner_image"], row["runner_image_version"] = m.group(1), m.group(2)
                m = re.search(r"Successfully set up CPython \(([\d.]+)\)", log)
                if m:
                    row["python"] = m.group(1)
                m = re.search(r"Successfully installed (.*)", log)
                if m:
                    pk = dict(re.match(r"(.+)-([\d.]+\w*)$", p).groups() for p in m.group(1).split() if re.match(r"(.+)-([\d.]+\w*)$", p))
                    row["django"], row["wagtail"], row["psycopg"] = pk.get("django", pk.get("Django", "")), pk.get("wagtail", ""), pk.get("psycopg", "")
                    row["resolved_dependency_count"] = len(pk)
                m = re.search(r"Cache restored|Cache hit|cache is not found|Cache restored successfully", log)
                row["pip_cache"] = "hit" if m and "not found" not in m.group(0) else ("miss" if m else "")
                m = re.search(r"postgres:17-alpine.*?\n", log)
                tail = re.search(r"(OK|FAILED[^\n]*)\s*\n[^\n]*Destroying test database", log)
                row["unittest_verdict"] = tail.group(1) if tail else ""
            if name == "build":
                row["build_job_s"] = secs(job["started_at"], job["completed_at"])
            if name == "deploy":
                row["deploy_job_s"] = secs(job["started_at"], job["completed_at"])
    rows.append(row)

cols = ["run_number", "url", "created_utc", "commit_sha", "trigger", "branch", "result", "run_attempt", "runner_labels",
        "runner_image", "runner_image_version", "python", "django", "wagtail", "psycopg", "resolved_dependency_count",
        "pip_cache", "tests_found", "test_count", "unittest_reported_s", "unittest_verdict", "test_queue_s", "setup_job_s",
        "postgres_init_s", "checkout_s", "setup_python_s", "pip_install_s", "migration_check_s", "test_step_s",
        "test_job_s", "build_queue_s", "build_job_s", "deploy_queue_s", "deploy_job_s", "total_workflow_s"]
with open(out, "w", newline="") as fh:
    w = csv.DictWriter(fh, cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
print(len(rows), "runs;", sum(1 for r in rows if r.get("test_count")), "with parsed test logs")
