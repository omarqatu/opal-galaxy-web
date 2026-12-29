#!/usr/bin/env python3
"""Build Test-Suite-Engineering-Audit.xlsx from the CSV/JSON files in docs/test-audit/data.

Usage: make_xlsx.py <data dir> <out.xlsx>      (requires openpyxl)
Every sheet: frozen header row, auto-filter, readable column widths, wrapped text.
"""
import csv, json, os, sys
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.formatting.rule import CellIsRule, ColorScaleRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

data, out = sys.argv[1], sys.argv[2]
NAVY, GOLD, LIGHT = "1F2A44", "C9A227", "EEF1F6"
HEAD = PatternFill("solid", fgColor=NAVY)
thin = Side(style="thin", color="D0D5DD")


def read(name):
    with open(os.path.join(data, name), encoding="utf-8") as fh:
        return list(csv.reader(fh))


def num(v):
    if isinstance(v, str) and v and len(v) < 18:
        try:
            return int(v) if v.lstrip("-").isdigit() else float(v)
        except ValueError:
            return v
    return v


def sheet(wb, title, rows, widths=None, wrap=True, max_width=60):
    ws = wb.create_sheet(title)
    for r in rows:
        ws.append([num(c) if not (isinstance(c, str) and c[:1] in "=+-@" and not c.lstrip("-").replace(".", "").isdigit()) else "'" + c for c in r])
    for cell in ws[1]:
        cell.fill, cell.font = HEAD, Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = "C2" if len(rows[0]) > 6 else "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, head in enumerate(rows[0], 1):
        longest = max([len(str(head))] + [len(str(r[i - 1])) for r in rows[1:200] if i - 1 < len(r)])
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(head, max(9, min(max_width, longest + 2)))
    if wrap and len(rows) < 400:
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    return ws


def col(rows, name):
    return get_column_letter(rows[0].index(name) + 1)


def colour_scale(ws, rows, name):
    c = col(rows, name)
    ws.conditional_formatting.add(f"{c}2:{c}{len(rows)}", ColorScaleRule(start_type="min", start_color="FFFFFF", mid_type="percentile", mid_value=90, mid_color="FFE699", end_type="max", end_color="F8696B"))


def flag(ws, rows, name, mapping):
    c = col(rows, name)
    for text, colour in mapping.items():
        ws.conditional_formatting.add(f"{c}2:{c}{len(rows)}", FormulaRule(formula=[f'LEFT({c}2,{len(text)})="{text}"'], fill=PatternFill("solid", bgColor=colour, fgColor=colour)))


CRIT = {"P0": "F4B6B6", "P1": "FBD9A5", "P2": "FFF2B3", "P3": "DDEBD5"}
SEC = {"Critical": "F4B6B6", "High": "FBD9A5", "Medium": "FFF2B3", "Low": "DDEBD5"}
RISK = {"High": "F4B6B6", "Medium": "FFF2B3", "Low": "DDEBD5"}

wb = Workbook()
dash = wb.active
dash.title = "Executive dashboard"
S = json.load(open(os.path.join(data, "performance-summary.json")))
X = json.load(open(os.path.join(data, "audit-summary.json")))

dash["A1"] = "Opal Galaxy — Test-Suite Engineering Audit (Phase 0)"
dash["A1"].font = Font(size=18, bold=True, color=NAVY)
dash["A2"] = f"Audited commit {X['audited_commit']} · audit date {X['audit_date']} · document version {X['version']}"
dash["A2"].font = Font(italic=True, color="555555")
r = 4
for label, value, note in X["dashboard"]:
    dash.cell(r, 1, label).font = Font(bold=True)
    dash.cell(r, 2, value)
    dash.cell(r, 3, note).font = Font(color="666666")
    for c in (1, 2, 3):
        dash.cell(r, c).border = Border(bottom=thin)
        dash.cell(r, c).alignment = Alignment(wrap_text=True, vertical="top")
    r += 1
dash.column_dimensions["A"].width, dash.column_dimensions["B"].width, dash.column_dimensions["C"].width = 46, 30, 80

# chart data blocks on the dashboard (to the right)
def block(ws, top, left, title, header, rows):
    ws.cell(top, left, title).font = Font(bold=True, color=NAVY)
    for j, h in enumerate(header):
        cell = ws.cell(top + 1, left + j, h); cell.fill, cell.font = HEAD, Font(color="FFFFFF", bold=True)
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            ws.cell(top + 2 + i, left + j, v)
    return top + 2, top + 1 + len(rows)

phases = [(k, v.get("t", 0)) for k, v in S["phase_totals"].items()]
a, b = block(dash, 4, 5, "Where the suite's time goes (seconds, exclusive phases, profile run)", ["Phase", "Seconds"], phases)
ch = BarChart(); ch.type = "bar"; ch.title = "Time by phase (s)"; ch.legend = None
ch.add_data(Reference(dash, min_col=6, min_row=a - 1, max_row=b), titles_from_data=True); ch.set_categories(Reference(dash, min_col=5, min_row=a, max_row=b))
ch.height, ch.width = 8, 16; dash.add_chart(ch, "H4")

attr = S["bottleneck_attribution"]
rows = [("PBKDF2 password hashing", attr["password_hashing_s"]), ("SQL round trips", attr["sql_roundtrips_s"]),
        ("Image encode + renditions + storage (upper bound)", attr["image_encode_s"] + attr["rendition_s"] + attr["storage_save_s"]),
        ("Remaining Python / framework", attr["remaining_python_and_framework_s_lower_bound"])]
a, b = block(dash, 22, 5, "Bottleneck attribution (seconds of the run_suite stage)", ["Component", "Seconds"], rows)
pie = PieChart(); pie.title = "Bottleneck attribution"
pie.add_data(Reference(dash, min_col=6, min_row=a - 1, max_row=b), titles_from_data=True); pie.set_categories(Reference(dash, min_col=5, min_row=a, max_row=b))
pie.height, pie.width = 8, 12; dash.add_chart(pie, "H22")

crit = [(k, v["tests"], v["seconds"]) for k, v in sorted(S["by_business_criticality"].items())]
a, b = block(dash, 30, 5, "Tests by business criticality", ["Criticality", "Tests", "Seconds"], crit)
ch = BarChart(); ch.title = "Tests by business criticality"; ch.legend = None
ch.add_data(Reference(dash, min_col=6, min_row=a - 1, max_row=b), titles_from_data=True); ch.set_categories(Reference(dash, min_col=5, min_row=a, max_row=b))
ch.height, ch.width = 7, 12; dash.add_chart(ch, "H40")
dash.column_dimensions["E"].width = 48

inv = read("test-inventory.csv")
ws = sheet(wb, "Test inventory", inv, wrap=False, max_width=46)
for name in ("Total duration", "Setup duration", "Test body duration", "Teardown duration", "Database query count", "Hash s"):
    colour_scale(ws, inv, name)
flag(ws, inv, "Business criticality", CRIT); flag(ws, inv, "Security criticality", SEC); flag(ws, inv, "Modification risk", RISK)

mod = read("module-summary.csv"); ws = sheet(wb, "Module summary", mod); colour_scale(ws, mod, "Total s"); colour_scale(ws, mod, "Hash s")
ch = BarChart(); ch.type = "bar"; ch.title = "Total seconds by test module"; ch.legend = None
ch.add_data(Reference(ws, min_col=mod[0].index("Total s") + 1, min_row=1, max_row=len(mod)), titles_from_data=True)
ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=len(mod))); ch.height, ch.width = 18, 22
ws.add_chart(ch, f"A{len(mod) + 4}")

cls = read("test-class-summary.csv"); ws = sheet(wb, "Class summary", cls, wrap=False); colour_scale(ws, cls, "Class total s (class phases + tests)"); colour_scale(ws, cls, "Hash s (tests)")

perf = wb.create_sheet("Performance analysis")
r = 1
def table(ws, r, title, rows):
    ws.cell(r, 1, title).font = Font(bold=True, size=12, color=NAVY); r += 1
    for j, h in enumerate(rows[0], 1):
        c = ws.cell(r, j, h); c.fill, c.font = HEAD, Font(color="FFFFFF", bold=True); c.alignment = Alignment(wrap_text=True)
    for row in rows[1:]:
        r += 1
        for j, v in enumerate(row, 1):
            ws.cell(r, j, num(v))
    return r + 2
r = table(perf, r, "Unchanged baseline runs (PostgreSQL 17, serial)", [["Run", "Started (UTC)", "Tests", "unittest s", "Wall s", "DB setup s", "DB teardown s", "User CPU s", "Sys CPU s", "CPU/wall", "Peak RSS MB", "Verdict"]] +
          [[b["label"], b["started_utc"][:19], b["tests"], b["unittest_s"], b["wall_s"], b["db_setup_s"], b["db_teardown_s"], b["user_cpu_s"], b["sys_cpu_s"], b["cpu_over_wall"], b["peak_rss_mb"], b["verdict"]] for b in S["baseline_runs"]])
r = table(perf, r, "Per-test duration distribution (seconds)", [list(S["per_test_distribution_s"].keys()), list(S["per_test_distribution_s"].values())])
r = table(perf, r, "Duration histogram", [["From s", "To s", "Tests", "Seconds"]] + [[h["from_s"], h["to_s"] if h["to_s"] is not None else "∞", h["tests"], h["seconds"]] for h in S["duration_histogram"]])
hist_end = r - 2
ch = BarChart(); ch.title = "Seconds by per-test duration bucket"; ch.legend = None
ch.add_data(Reference(perf, min_col=4, min_row=hist_end - len(S["duration_histogram"]), max_row=hist_end), titles_from_data=True)
ch.set_categories(Reference(perf, min_col=1, min_row=hist_end - len(S["duration_histogram"]) + 1, max_row=hist_end)); ch.height, ch.width = 8, 16
perf.add_chart(ch, "N2")
r = table(perf, r, "Phase totals (exclusive seconds) with sub-measurements", [["Phase", "Seconds", "SQL statements", "SQL s", "PBKDF2 calls", "PBKDF2 s", "Image encodes", "Renditions", "Storage saves"]] +
          [[k, v.get("t", 0), int(v.get("sql_n", 0)), v.get("sql_t", 0), int(v.get("hash_n", 0)), v.get("hash_t", 0), int(v.get("pil_save_n", 0)), int(v.get("rend_n", 0)), int(v.get("fs_save_n", 0))] for k, v in S["phase_totals"].items()])
r = table(perf, r, "SQL statements by verb", [["Verb", "Statements", "Seconds"]] + [[k, v["n"], v["t"]] for k, v in S["sql_verbs"].items()])
for name, title in (("top-slowest-tests.csv", "Top 100 slowest tests"), ("top-setup-operations.csv", "Top 30 setUp operations"), ("top-shared-fixtures.csv", "Top 30 shared class fixtures"), ("top-sql-statements.csv", "Most expensive SQL statement shapes")):
    r = table(perf, r, title, read(name))
for i in range(1, 18):
    perf.column_dimensions[get_column_letter(i)].width = 16
perf.column_dimensions["B"].width = 60; perf.column_dimensions["C"].width = 44
perf.freeze_panes = "A2"

sheet(wb, "Dependency matrix", read("test-dependencies.csv"), wrap=False, max_width=80)
tr = read("test-traceability.csv"); ws = sheet(wb, "Traceability", tr, wrap=False, max_width=50); flag(ws, tr, "Business criticality", CRIT)
cov = read("coverage-matrix.csv"); ws = sheet(wb, "Coverage matrix", cov)
dg = read("duplicate-groups.csv"); ws = sheet(wb, "Duplicate groups", dg, wrap=False, max_width=50); flag(ws, dg, "Risk assessment", RISK)
pt = read("protected-tests.csv"); ws = sheet(wb, "Protected tests", pt, wrap=False, max_width=60); flag(ws, pt, "Business criticality", CRIT); flag(ws, pt, "Security criticality", SEC); flag(ws, pt, "Modification risk", RISK)
ci = read("ci-history.csv"); ws = sheet(wb, "CI history", ci, wrap=False, max_width=28); colour_scale(ws, ci, "unittest_reported_s")
n = sum(1 for row in ci[1:] if row[ci[0].index("unittest_reported_s")])
lc = LineChart(); lc.title = "CI: unittest seconds per run (newest first)"; lc.height, lc.width = 9, 24
lc.add_data(Reference(ws, min_col=ci[0].index("unittest_reported_s") + 1, min_row=1, max_row=n + 1), titles_from_data=True)
lc.set_categories(Reference(ws, min_col=1, min_row=2, max_row=n + 1)); ws.add_chart(lc, f"A{len(ci) + 4}")
pr = read("parallel-readiness.csv"); ws = sheet(wb, "Parallel readiness", pr, wrap=False, max_width=60)
flag(ws, pr, "Classification", {"Parallel safe with": "FFF2B3", "Parallel safe": "DDEBD5", "Requires serialization": "F4B6B6", "Requires further": "FBD9A5"})
ex = read("optimization-experiments.csv"); ws = sheet(wb, "Optimization experiments", ex, max_width=48)
bl = read("optimization-backlog.csv"); ws = sheet(wb, "Optimization backlog", bl, max_width=48); flag(ws, bl, "Priority", {"1": "F4B6B6"})
rk = read("risk-register.csv"); ws = sheet(wb, "Risk register", rk, max_width=48); flag(ws, rk, "Severity", {"High": "F4B6B6", "Medium": "FFF2B3", "Low": "DDEBD5"})
wb.save(out)
print("saved", out, [s.title for s in wb.worksheets])
