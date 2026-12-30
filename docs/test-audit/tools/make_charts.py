#!/usr/bin/env python3
"""Render the audit's charts as PNG files (matplotlib).  Usage: make_charts.py <data dir> <out dir>"""
import csv, json, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

data, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
S = json.load(open(os.path.join(data, "performance-summary.json")))
NAVY, GOLD, GREY, RED = "#1F2A44", "#C9A227", "#8A94A6", "#B5483A"
plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False, "figure.dpi": 160})


def rows(name):
    return list(csv.DictReader(open(os.path.join(data, name), encoding="utf-8")))


# 1 phase totals
ph = S["phase_totals"]; order = ["setUp", "body", "django_post", "setUpTestData", "class_setup", "django_pre", "tearDown", "cleanups", "class_teardown"]
fig, ax = plt.subplots(figsize=(7, 3.2))
vals = [ph[p].get("t", 0) for p in order]; hashes = [ph[p].get("hash_t", 0) for p in order]
ax.barh(order[::-1], vals[::-1], color=NAVY, label="phase time")
ax.barh(order[::-1], hashes[::-1], color=GOLD, label="of which PBKDF2 hashing")
ax.set_xlabel("seconds (exclusive, profile run)"); ax.legend(frameon=False); ax.set_title("Where the suite's time goes, by phase")
fig.tight_layout(); fig.savefig(os.path.join(out, "phase-totals.png")); plt.close(fig)

# 2 attribution
a = S["bottleneck_attribution"]
labels = ["PBKDF2 hashing", "SQL round trips", "Images/renditions/storage", "Other Python + framework"]
vals = [a["password_hashing_s"], a["sql_roundtrips_s"], a["image_encode_s"] + a["rendition_s"] + a["storage_save_s"], a["remaining_python_and_framework_s_lower_bound"]]
fig, ax = plt.subplots(figsize=(5.2, 3.2))
ax.pie(vals, labels=[f"{l}\n{v:.0f}s" for l, v in zip(labels, vals)], colors=[GOLD, NAVY, GREY, "#C8CFDA"], autopct="%1.0f%%", startangle=90, textprops={"fontsize": 8})
ax.set_title("Bottleneck attribution (run_suite stage)"); fig.tight_layout(); fig.savefig(os.path.join(out, "attribution.png")); plt.close(fig)

# 3 cumulative distribution / Pareto
inv = rows("test-inventory.csv"); d = sorted((float(r["Total duration"]) for r in inv), reverse=True); tot = sum(d); cum = 0; ys = []
for v in d:
    cum += v; ys.append(100 * cum / tot)
fig, ax = plt.subplots(figsize=(6, 3.2))
ax.plot([100 * (i + 1) / len(d) for i in range(len(d))], ys, color=NAVY)
ax.axhline(80, color=GOLD, ls="--", lw=.8); ax.set_xlabel("% of tests, slowest first"); ax.set_ylabel("% of per-test time")
ax.set_title("Cumulative execution-time distribution (Pareto)"); ax.grid(alpha=.25)
fig.tight_layout(); fig.savefig(os.path.join(out, "pareto.png")); plt.close(fig)

# 4 histogram
h = S["duration_histogram"]; names = [f"{x['from_s']}–{x['to_s'] if x['to_s'] is not None else '∞'}s" for x in h]
fig, ax1 = plt.subplots(figsize=(6.5, 3.2)); ax2 = ax1.twinx(); ax2.spines["right"].set_visible(True)
ax1.bar(names, [x["tests"] for x in h], color=NAVY, width=.6); ax2.plot(names, [x["seconds"] for x in h], color=GOLD, marker="o")
ax1.set_ylabel("tests (bars)"); ax2.set_ylabel("seconds in bucket (line)"); ax1.set_title("Per-test duration distribution"); ax1.tick_params(axis="x", rotation=30)
fig.tight_layout(); fig.savefig(os.path.join(out, "histogram.png")); plt.close(fig)

# 5 modules
m = sorted(rows("module-summary.csv"), key=lambda r: -float(r["Total s"]))[:20]
fig, ax = plt.subplots(figsize=(7, 4.6))
ax.barh([r["Module"] for r in m][::-1], [float(r["Total s"]) for r in m][::-1], color=NAVY)
ax.barh([r["Module"] for r in m][::-1], [float(r["Hash s"]) for r in m][::-1], color=GOLD)
ax.set_xlabel("seconds (gold = PBKDF2 hashing)"); ax.set_title("Twenty most expensive test modules"); ax.tick_params(axis="y", labelsize=7)
fig.tight_layout(); fig.savefig(os.path.join(out, "modules.png")); plt.close(fig)

# 6 CI history
ci = [r for r in rows("ci-history.csv") if r["unittest_reported_s"]][::-1]
fig, ax1 = plt.subplots(figsize=(7, 3.2)); ax2 = ax1.twinx(); ax2.spines["right"].set_visible(True)
x = [int(r["run_number"]) for r in ci]
ax1.plot(x, [float(r["unittest_reported_s"]) / 60 for r in ci], color=NAVY, marker=".", label="suite minutes")
ax2.plot(x, [int(r["test_count"]) for r in ci], color=GOLD, label="tests")
ax1.set_xlabel("GitHub Actions run number"); ax1.set_ylabel("suite duration, minutes"); ax2.set_ylabel("tests")
ax1.set_title("CI: suite duration and size, runs #104–#163"); ax1.grid(alpha=.25)
fig.tight_layout(); fig.savefig(os.path.join(out, "ci-history.png")); plt.close(fig)

# 7 experiments
ex = [r for r in rows("optimization-experiments.csv") if r.get("Chart seconds")]
if ex:
    ex = [{"Chart label": "Baseline: unchanged, serial (mean of 3 runs)", "Chart seconds": S["baseline_stats"]["mean_s"]}] + ex
if ex:
    fig, ax = plt.subplots(figsize=(7, 3.4))
    ax.barh([r["Chart label"] for r in ex][::-1], [float(r["Chart seconds"]) / 60 for r in ex][::-1], color=[RED if r["Chart label"].startswith("Baseline") else NAVY for r in ex][::-1])
    ax.set_xlabel("suite wall-clock, minutes (measured in the audit environment)"); ax.set_title("Measured experiments")
    ax.tick_params(axis="y", labelsize=7); fig.tight_layout(); fig.savefig(os.path.join(out, "experiments.png")); plt.close(fig)

# 8 baselines
b = S["baseline_runs"]
fig, ax = plt.subplots(figsize=(4.5, 3))
ax.bar([x["label"] for x in b], [x["unittest_s"] for x in b], color=NAVY); ax.set_ylabel("seconds"); ax.set_title("Unchanged baseline, three runs")
for i, x in enumerate(b):
    ax.text(i, x["unittest_s"], f"{x['unittest_s']:.0f}", ha="center", va="bottom", fontsize=8)
fig.tight_layout(); fig.savefig(os.path.join(out, "baselines.png")); plt.close(fig)
print("charts written to", out)
