# Audit tools

Small, dependency-light scripts that produced every number in this audit. They read the repository and run
its tests; **none of them modifies application code, tests, settings, requirements or workflows.** Experimental
settings live here (`audit_settings.py`), not in `opal/`. Anything that patches source does so only in a
disposable copy of the checkout and refuses to run inside a git working tree.

All commands assume PostgreSQL 17 is running as described in `CLAUDE.md` and:

```bash
export DEBUG=1 DATA_DIR=/tmp/data DATABASE_URL=postgres://opal:opal@localhost:5432/opal
export PYTHONPATH=docs/test-audit/tools
```

| Tool | Purpose | Typical use |
|---|---|---|
| `timed_run.py` | Run a command and record wall time, child CPU, peak RSS and block I/O as JSON | `python docs/test-audit/tools/timed_run.py out.json out.log -- python manage.py test --noinput --timing` |
| `static_inventory.py` | AST scan of every test class and method (no imports, no database) | `python docs/test-audit/tools/static_inventory.py . static.json` |
| `audit_runner.py` | `DiscoverRunner` subclass: exclusive per-phase timing, SQL, hashing, media, storage, thread and socket counters per test and per class | `AUDIT_OUT=p.json python manage.py test --noinput --testrunner=audit_runner.AuditRunner` (`AUDIT_LIST_ONLY=1` lists tests without running them) |
| `audit_settings.py` | Experimental settings layered over `opal.settings` | `AUDIT_FAST_HASH=1 python manage.py test --settings=audit_settings` (`AUDIT_MEM_MEDIA=1` for in-memory storage) |
| `cpu_sampler.py` | Sample CPU share of the test process and PostgreSQL from `/proc` | started alongside a baseline run |
| `coverage_contexts.py` | Per-test source files (`map`) or tests executing a line (`line`) from a coverage data file recorded with dynamic contexts | see 08 |
| `mutation_sample.py` | Apply 20 named single-line mutants in a **copy** of the repository and run the tests that execute each mutated line | `python docs/test-audit/tools/mutation_sample.py <repo> <copy dir> <coverage.sqlite> out.csv` |
| `exp_fixture_patch.py` | Apply experimental fixture changes B/D to a **copy** (refuses a directory containing `.git`) | see 11 |
| `ci_collect.py` | GitHub Actions run history and job-log timings → `data/ci-history.csv` | `python docs/test-audit/tools/ci_collect.py <owner/repo> <work dir> out.csv [runs with logs]` (uses `gh api`) |
| `rubric.py` | Functional areas and the classification rules (level, purpose, polarity, criticality) | imported by `build_inventory.py` |
| `build_inventory.py` | Merge static scan, discovery, profiles, coverage contexts and order runs into the inventory and its companion CSVs | see `--help` |
| `build_registers.py` | Protected-test register and parallel-readiness register | `python docs/test-audit/tools/build_registers.py docs/test-audit/data` |
| `build_coverage_matrix.py` | Coverage matrix by source file and by functional area | |
| `analyze.py` | Statistics, rankings, Pareto, variability → `performance-summary.json`, `top-*.csv` | |
| `lang_probe_runner.py` | Test runner that logs the language each test inherits from its predecessor and can reset it (evidence for FND-18; simulates R-26 without editing a test) | `AUDIT_LANG_LOG=/tmp/lang AUDIT_LANG_RESET=1 python manage.py test --parallel 4 --testrunner=lang_probe_runner.LangProbeRunner` |
| `collect_runs.py` | Summarise the JSON/log pairs written by `timed_run.py` into one CSV (`data/experiment-runs.csv`) | `python docs/test-audit/tools/collect_runs.py <runs dir> out.csv` |
| `shard_model.py` | Longest-processing-time packing of measured class totals into N shards | `python docs/test-audit/tools/shard_model.py p.json out.csv` |
| `make_charts.py`, `make_xlsx.py`, `make_pdf.py` | Charts, the Excel workbook and the PDF report from the data and Markdown files | |

## Re-measuring after a change (the Phase 1 loop)

1. `static_inventory.py` before and after → diff of test identifiers and assertion counts (must be empty or
   explained).
2. One `audit_runner.py` run → hash calls, SQL statements and fixture builds per test (count budgets, 15 §15.2).
3. `mutation_sample.py` → the same mutants are still killed.
4. A coverage run → totals not lower than 93.0 % statements / 85.5 % branches.

Extra packages used by the audit only (never added to `requirements.txt`): `coverage`, `tblib`, `matplotlib`,
`markdown`, `openpyxl`; `mermaid` (npm) for rendering diagrams in the PDF. They were installed with
`pip --target` into a scratch directory outside the repository.
