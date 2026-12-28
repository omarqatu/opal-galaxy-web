# Test-suite engineering audit — manifest and progress checkpoint

| Field | Value |
|---|---|
| Repository | `omarqatu/opal-galaxy-web` |
| Audited commit (main) | `f6ad043d0689fee9da74cea8b01e01e81e7be346` |
| Audit branch | `claude/modest-knuth-q6vey1` |
| Audit date | 2026-12-28 (UTC) |
| Phase | 0 — discovery, assessment, optimization strategy (read-only) |
| Document version | 1.0 |

## Rules in force
No application code, test code, settings, workflow, requirements or migration is modified. Everything the
audit adds lives under `docs/test-audit/`. Experiments ran from out-of-tree settings modules, command-line
flags, isolated `pip --target` directories and disposable copies of the checkout.

## Checkpoints
Each line is updated when the section's evidence is on disk. `DONE` means the deliverable exists and was
validated; `PARTIAL` names what is missing; `BLOCKED` names the limitation.

| # | Section | Status | Evidence / deliverable |
|---|---|---|---|
| 3 | Repository and test discovery | DONE | `tools/static_inventory.py`, `tools/audit_runner.py` (list mode): 2,090 static = 2,090 runtime |
| 9 | CI history collection | DONE | `tools/ci_collect.py`, `data/ci-history.csv` (163 runs, 60 with parsed logs) |
| 8 | Performance baseline | IN PROGRESS | — |
| 4–7 | Inventory, classification, architecture, traceability | IN PROGRESS | — |
| 10–13 | Duplication, coverage, protected tests, parallel readiness | PENDING | — |
| 14 | Optimization experiments | PENDING | — |
| 15–17 | Target architecture, backlog, risk register | PENDING | — |
| 18 | Deliverables (Markdown, CSV/JSON, XLSX, PDF, Arabic summary) | PENDING | — |
