# 15 — Acceptance and rollback

This document defines how a future optimization project proves that it changed speed and nothing else, and how
each change is undone. Nothing here was executed against the repository; the audit tools it refers to exist in
`tools/` and were used to produce the baseline that these criteria compare against.

## 15.1 Reference baseline (frozen by this audit)

| Artefact | Meaning | File |
|---|---|---|
| Test identity | The 2,090 fully qualified test identifiers at `f6ad043` and, per test, its assertion calls | `data/test-inventory.json` |
| Behavioural footprint | Per test: SQL statement count, tables touched, PBKDF2 calls, image encodes, storage writes | `data/test-inventory.csv` columns 30–39 and supplementary columns |
| Coverage | Statement and branch coverage per module | `data/coverage-matrix.csv` |
| Mutation sample | 20 mutants and their verdicts | `data/mutation-sample.csv` |
| Timing | Three serial runs on PostgreSQL 17 | `data/performance-summary.json` |

## 15.2 Acceptance criteria that apply to every optimization pull request

| # | Criterion | How to check | Tool |
|---|---|---|---|
| AC-1 | **Same tests.** The set of fully qualified test identifiers is unchanged unless the PR's stated purpose is to add tests. No test is removed, skipped, marked `expectedFailure` or renamed. *Single documented exception: R-23, which stops 98 inherited re-executions — executed identifiers fall from 2,090 to 1,992 while the set of distinct test functions (1,992) is unchanged; that PR must list the 98 identifiers and show each function still runs in its defining class* | Runtime discovery before and after; set difference must be empty | `audit_runner.py` with `AUDIT_LIST_ONLY=1` |
| AC-2 | **Same assertions.** For every test whose source the PR touches, the list of assertion calls is unchanged (order-insensitive), unless the PR strengthens it | Diff of the `asserts` arrays | `static_inventory.py` |
| AC-3 | **Same outcomes.** 2,090 pass, 0 skipped, 0 expected failures, on PostgreSQL 17, in default order, `--reverse` and one `--shuffle` seed | Three runs | `manage.py test` |
| AC-4 | **Same behavioural footprint.** For tests the PR did not intend to change, the test-body SQL statement count is identical; for tests whose fixture moved, body statement count is identical and setUp statements decrease | Compare profile JSON before/after | `audit_runner.py` |
| AC-5 | **Coverage does not fall.** Statement and branch coverage of `core`, `catalog`, `sitemcp`, `sitecontent` are each ≥ the baseline value, per module | `coverage report` | `coverage.py` (isolated) |
| AC-6 | **Mutation sample unchanged.** Every mutant that was KILLED at baseline is still KILLED | Re-run the sample | `mutation_sample.py` |
| AC-7 | **Protected tests untouched in meaning.** For every test in `protected-tests.csv`, only the changes listed in its "Permitted optimization approach" were made | Review against the register | reviewer |
| AC-8 | **No production effect.** `opal/settings.py` resolves the same `PASSWORD_HASHERS` and `STORAGES["default"]` as before when started without `test` in `sys.argv`; `makemigrations --check --dry-run` reports no changes; the Dockerfile is unchanged | A guard test plus the migration check | CI |
| AC-9 | **Measured improvement stated honestly.** The PR description gives before/after seconds from the same machine in the same session, the PostgreSQL version, and the statement/hash counts (which are noise-free) | PR template | author |

## 15.3 Phase gates

| Phase | Exit criterion | Evidence |
|---|---|---|
| 1 — Quick wins | AC-1…AC-9 hold; suite time on the audit machine falls by at least the measured EXP-A share; guard test for production hashing exists | CI run + profile |
| 2 — Fixtures and database | For each converted base class: AC-2 and AC-4 for all its descendants; no new failure under `--shuffle` | Profile diff per base class |
| 3 — Parallel readiness | Ten consecutive green `--parallel N` runs on CI with zero re-runs; `DATA_DIR` is per worker; `tblib` present so a failure is readable | CI history |
| 4 — Architecture | Every test moved between levels keeps its ID's assertions (AC-2) and a row in the traceability matrix | `test-traceability.csv` regenerated |
| 5 — CI/CD | The full suite remains a required check before `build`; total workflow time recorded for 20 runs | `ci_collect.py` |
| 6 — Governance | Budgets on counts are enforced and documented; this audit's tools run from a documented command | CI |

## 15.4 Rollback

Every recommended change is reversible by reverting one pull request, because each is confined to test code,
test-only settings or the workflow file. None requires a data migration or touches stored data.

| Change | Rollback | Data impact |
|---|---|---|
| Test-only password hasher (R-01) | Revert the settings lines; tests run with PBKDF2 again | None (test databases are disposable) |
| `setUp` → `setUpTestData` (R-03, R-04) | Revert the PR for that base class; one base class per PR keeps the revert small | None |
| Per-worker or in-memory test storage (R-05, R-09) | Revert the settings hook | None |
| `--parallel` in CI (R-10) | Change the workflow flag back to serial; the suite stays valid serially because AC-3 is checked in every order | None |
| Sharded jobs (R-11) | Collapse the matrix to one job | None |
| PR concurrency group (R-17) | Delete the `concurrency` key | None |
| Lock file (R-21) | Restore `requirements.txt` ranges | None |

**Rollback trigger:** any of — a protected test changes outcome; a previously killed mutant survives; coverage of
a module falls; two unexplained red runs within ten after a parallelism change.
