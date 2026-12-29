# 00 — Executive summary

**Test-suite engineering audit, Phase 0 (discovery, assessment, optimization strategy) — read-only.**

| | |
|---|---|
| Repository | `omarqatu/opal-galaxy-web` |
| Audited commit (`main`) | `f6ad043d0689fee9da74cea8b01e01e81e7be346` |
| Audit branch | `claude/modest-knuth-q6vey1` |
| Audit date | 28–29 December 2026 (UTC) |
| Environment | PostgreSQL 17.12 (`postgres:17-alpine`), Python 3.13.18, Django 5.2.20, Wagtail 7.0.10, 4-core container |
| Changes to application, tests, settings, workflows, requirements, migrations | **None.** Everything added is under `docs/test-audit/` |
| Document version | 1.0 |

## The answer in five sentences

The suite is healthy and unusually thorough: **2,090 tests, all passing in every one of the complete serial
runs made for this audit**, 93.0 % statement and 85.5 % branch coverage, and 15 of 20 sampled
security mutants detected (the survivors: one redundant pair and 3 small, genuine gaps). It is slow for two reasons that have nothing to do with what the tests check:
**30 % of the time is production-strength password hashing of test accounts, and the whole suite runs on one
core while three stand idle.** Removing the first (two settings lines, measured: **−28.4 %**, no failure) and
using the idle cores (measured: **3.8×**, after fixing one order-dependent test) took the complete suite from
**32.6 minutes to 6.5 minutes** in the audit container, with every test still executed.
A pull-request gate of about **6–10 minutes** on GitHub, instead of today's 21–32, is a realistic target
without removing, skipping or weakening any test; 5 minutes is a stretch goal; 3 minutes is not achievable
for the complete suite. Nothing has been implemented: this pull request contains documentation, sanitized
measurements and reproducible audit tools only.

## Key figures

| Measure | Value | Evidence |
|---|---|---|
| Tests discovered statically / at runtime / executed | 2,090 / 2,090 / 2,090 (0 skipped) | VERIFIED |
| Test classes / modules / applications | 317 (+16 abstract bases) / 47 / 4 | VERIFIED |
| `TestCase` / `TransactionTestCase` / `SimpleTestCase` | 1,948 / 119 / 23 | VERIFIED |
| Baseline duration, three unchanged serial runs | 1,947.3 / 1,931.2 / 1,995.3 s — mean **1,958.0 s (32 min 38 s)**, CV 1.39 % | MEASURED |
| Same tests on GitHub Actions (6 runs) | 1,239–1,899 s test phase; job 21–32 min | VERIFIED (CI logs) |
| Share of the workflow spent in the test step | 91.7 % | VERIFIED |
| Password hashing | 3,654 hashes, 615.5 s, **30.4 %** | MEASURED |
| Fixture construction (`setUp` + class fixtures) | 1,043.6 s, **52 %** | MEASURED |
| `TransactionTestCase` tests | 5.7 % of tests, **33.0 %** of per-test time | MEASURED |
| CPU use | 0.77 of one core; 3 of 4 cores idle | MEASURED |
| Coverage | 93.0 % statements, 85.5 % branches (11,548 statements) | MEASURED |
| Mutation sample (20 single-line faults in security-critical code) | 15 of 20 killed; 5 survived = 1 redundant pair (killed together) + 3 genuine gaps | MEASURED |
| Duplication candidates | 70 groups (57 inherited re-run groups = 98 executions, 82.4 s; 11 same-shape; 2 identical bodies that are in fact distinct) | VERIFIED / MEASURED |
| Protected tests | **1,324** of 2,090 (63.3 %) in 18 categories | VERIFIED (rule-based, 09) |
| Flaky tests observed | 0 in serial runs; 1 order-dependent test exposed by parallel runs (FND-18) | MEASURED |

## Top verified bottlenecks

| # | Bottleneck | Size | Finding |
|---|---|---|---|
| 1 | Production PBKDF2 (1,000,000 iterations, 168.5 ms per hash) for every test account and login | 615.5 s, 30.4 % of the run; removing it measured −28.4 % | FND-01 |
| 2 | One process on a multi-core machine | 3 of 4 cores idle; `--parallel 4` measured 3.78× | FND-02, FND-13 |
| 3 | Identical fixtures rebuilt for every test (`setUp`) and for every small class (`setUpTestData`) | 731.8 s + 311.8 s = 52 % of the run (includes most of the hashing) | FND-03, FND-04 |
| 4 | Migration and other `TransactionTestCase` tests — necessary, but heavy and indivisible | 119 tests = 33 % of per-test time; one class alone ≈3 min | FND-06 |
| 5 | SQL volume produced by fixtures | 614,356 statements, 521 s; 55 % issued by fixtures; no pathological query | FND-14 |
| 6 | 98 inherited tests re-executed in subclasses with identical fixtures | 82.4 s | FND-17 |
| 7 | Image renditions concentrated in one module | 86.5 s, 78 % of it in `core.tests` | FND-16 |

Not bottlenecks (measured): disk I/O (1.9 s of storage saves), the database server (4 % CPU), dependency
installation in CI (8–14 s, cache hit 60/60), memory (peak 505 MB).

## What the experiments showed

| Experiment | Result | Class |
|---|---|---|
| A — fast hasher under test | 2023.1 s → 1449.5 s (**-28.4 %**), 2,090 tests OK | Measured improvement |
| B/C — accounts built once per class (`sitemcp`, disposable copy) | 791.3 s → 566.4 s (-28.4 %), hashes −52 %, 828 tests OK. **Overlaps A — not additive** | Measured (subset) |
| D — memoised image bytes | ≈1 s | Measured: negligible |
| E — in-memory media storage | no gain; 22 tests fail | Measured: rejected |
| I — `--parallel` | 2 workers 900 s; 4 workers 518 s (3.78×); auto 505 s; only failure = FND-18 | Measured improvement |
| **A + I — both** | **392.9 s (6.5 min), 5.0× faster** | Measured improvement |
| J — sharding | 4 shards ≈522.4 s unchanged; floor ≈3 min (largest class) | Extrapolated |
| K — dependency caching | already effective | Measured (CI) |
| L — `--keepdb` | saves ≈14 s locally but is unsafe once a `TransactionTestCase` has run | Measured |
| F, G, H, M | analysis only | Theoretical / unverified |
| N — self-hosted runner | not performed; not recommended | Unverified |

## Defects and gaps the audit found on the way

1. **FND-18 — an order-dependent test.** `WorkingHoursValidationTests.test_every_weekday_is_offered_saturday_first`
   fails when the preceding test left Arabic active. It is the single failure in every parallel run and the
   real cause behind `TypeError: cannot pickle 'traceback' object` (which is only Django failing to report a
   worker failure because `tblib` is not installed). Reproduced serially with two tests; and with the language
   reset between tests by an out-of-tree probe, the complete suite passed under `--parallel 4` (2,090 tests, OK).
   One-line fix (R-26).
2. **FND-36, FND-37, FND-38 — three places where the code is right but no test would notice it going wrong.**
   The mutation sample left 3 genuine survivors: a token of an account deactivated by a bulk update is
   refused by a line no test exercises (FND-36, medium); the `Bearer` scheme is not pinned by a test that carries
   a valid token (FND-37, low); `is_approved` is asserted only on its true side (FND-38, low). Three small tests
   close them (R-13). Production behaviour is correct today.
3. **FND-35 — `--keepdb` is unsafe with this suite.** After any run containing a `TransactionTestCase`, the kept
   database has lost the rows migrations create and the next run fails in `setUpClass`. It silently invalidated
   the audit's first mutation run, which was discarded and repeated on fresh databases.

## Ten highest-priority recommendations

| Rank | ID | Recommendation | Expected saving / value | Evidence |
|---|---|---|---|---|
| 1 | R-26 | Fix the order-dependent test and reset the active language between tests | None by itself; unblocks R-10 | NOT APPLICABLE |
| 2 | R-01 | Test-only fast password hasher | 573.6 s of 2,023.1 s (−28.4 %) MEASURED in a paired run; ≈ −350 to −540 s on CI runners (ESTIMATED from the CI range 1,239–1,899 s) | MEASURED |
| 3 | R-02 | Guard test: production keeps PBKDF2 and the default storage | None (protection) | NOT APPLICABLE |
| 4 | R-16 | Keep the full suite as the mandatory gate before build and deploy | None now | NOT APPLICABLE |
| 5 | R-19 | Record runner hardware in the test job | None (observability) | NOT APPLICABLE |
| 6 | R-12 | Scheduled weekly run: shuffled order, serial, coverage, mutation sample | None (moves quality checks off the PR path) | NOT APPLICABLE |
| 7 | R-13 | Add the three tests the mutation sample showed missing; make the six assertion-free tests explicit | None | NOT APPLICABLE |
| 8 | R-25 | Document test conventions in CLAUDE.md | None (prevents regression) | NOT APPLICABLE |
| 9 | R-10 | Run the suite with --parallel in CI (tblib installed for readable failures) | 1439 s of 1958 s (-73.5 %) at 4 workers, MEASURED here; with R-01 as well: 393 s total (-79.9 %), MEASURED. CI: ESTIMATED 2.5×–3.8× (L-16) | MEASURED on the 4-core audit container; ESTIMATED for GitHub runners |
| 10 | R-23 | Stop re-running inherited tests: extract helpers from concrete test classes into test-less bases | 82.4 s (4.1 %) MEASURED as the cost of the 98 executions; less after R-01 | MEASURED |

The largest single lever after R-01 is **R-10 (`--parallel` in CI, rank 9)**: it ranks lower only
because its effect on GitHub runners is estimated, not measured, and it needs a workflow change. Full
backlog: 13 and `data/optimization-backlog.csv` (26 recommendations in six phases).

## Realistic target

| Stage | Audit container (test phase) | GitHub job (estimated) |
|---|---|---|
| Today | 1958 s (32.6 min) — measured | 21–32 min — verified |
| After Phase 1 (fast hasher) | ≈1403 s (23.4 min) — measured ratio | 16–24 min |
| After Phases 1 + 3 (plus `--parallel 4`) | **393 s (6.5 min) — measured** | **5–10 min** |
| After Phases 1–3 (fixtures as well) | ≈331–356 s — estimated | 4–9 min |

10 minutes: realistic. 5 minutes: plausible with little margin, robust only with sharding. 3 minutes: not
achievable for the complete suite (job overhead + database creation + one indivisible 3-minute migration
class). Details and arithmetic: 12 §12.5–12.6.

## Parallel readiness

101 classes parallel-safe, 206 safe with isolation changes (they passed in
parallel as they are), 10 migration classes that need a database of their own (which Django's
per-worker clones already provide), 0 requiring further investigation. Prerequisites: fix FND-18 and install `tblib` in the
test job (10).

## Main risks and uncertainties

- GitHub-hosted runners were not measured in parallel (the workflow may not be changed in this audit); CI
  figures are scaled from six runs whose durations differ by up to 1.43× for identical commits.
- The fast hasher must never reach production: it belongs only in the existing test branch of the settings,
  with a guard test (R-02).
- Fixture refactoring touches base classes used by up to 512 tests; it must proceed one class per pull
  request with count-based acceptance checks (15).
- 63 % of tests are protected: their assertions, permissions, locks and migrations must not be mocked or
  merged. The register (09) lists the permitted approach and safeguards per test.
- The mutation sample is 20 hand-picked mutants, not a mutation score.

Full register: 14 (16 risks). Limitations and open questions: 16.

## Effort

Phase 1 ≈ 1.5 days; Phase 2 ≈ 8–12 days; Phase 3 ≈ 4–6 days; Phases 4–6 ≈ 9–13 days. The first measurable
result (−28 %) needs one small pull request; the 6–10 minute gate needs Phases 1 and 3 (≈ 6–8 days).

## Recommended starting point for Phase 1

Three small pull requests, in this order: **R-26** (fix the order-dependent test), **R-01 + R-02** (fast
hasher under test with the guard test that production still uses PBKDF2), **R-17 + R-19** (workflow
hygiene, with Omar's approval for the workflow edit).

## Index of findings

| ID | Finding | Evidence | Where |
|---|---|---|---|
| FND-01 | 30.4 % of the run is production-strength password hashing of test accounts | MEASURED | 05 |
| FND-02 | The suite is CPU-bound in one Python process; three of four cores idle | MEASURED | 05 |
| FND-03 | Immutable accounts are created in `setUp` instead of once per class | VERIFIED, MEASURED | 02, 05 |
| FND-04 | Class fixtures are rebuilt for many small classes | MEASURED | 02 |
| FND-05 | The pyramid is inverted towards integration tests | VERIFIED, INFERRED | 02 |
| FND-06 | `TransactionTestCase` is used where needed and costs 33 % of per-test time | VERIFIED, MEASURED | 02, 05 |
| FND-07 | The Playwright browser test is not run by CI | VERIFIED | 02, 06 |
| FND-08 | Four base-class chains carry 62 % of the tests (fan-in) | VERIFIED | 04 |
| FND-09 | Core files are executed by 1,050–1,155 tests each, so selecting tests by changed path selects most of the suite | MEASURED | 04 |
| FND-10 | `DATA_DIR` is never cleaned: ≈12,000 files / ≈0.5 GB per run | MEASURED | 02, 10 |
| FND-11 | All workers of a parallel run would share that directory | VERIFIED | 10 |
| FND-12 | 120 tests start threads; 64 race real threads on real connections on purpose | MEASURED | 02, 10 |
| FND-13 | The suite runs serially; the pickle error only hides a failing test when `tblib` is missing | VERIFIED, MEASURED | 10 |
| FND-14 | No pathological query; SQL cost is volume from fixtures | MEASURED | 05 |
| FND-15 | Time is concentrated but flat: fixture cost, not a few outliers | MEASURED | 05 |
| FND-16 | Image cost is rendition generation, concentrated in `core.tests` | MEASURED | 05, 11 |
| FND-17 | 98 inherited tests are re-executed with identical fixtures | VERIFIED, MEASURED | 07 |
| FND-18 | One order-dependent test (active language leaks between tests) | MEASURED | 10 |
| FND-19 | Apart from FND-18 the suite passes under `--parallel 4` as it stands | MEASURED | 10 |
| FND-20 | Identical commits vary 1.05×–1.43× in duration on GitHub runners | VERIFIED | 06 |
| FND-21 | Equal test counts did not mean equal workload across CI runs | VERIFIED | 06 |
| FND-22 | Every deployment re-runs the complete suite on already-tested content | VERIFIED | 06 |
| FND-23 | Superseded pull-request pushes keep running | VERIFIED | 06 |
| FND-24 | Documentation-only changes run the full suite | VERIFIED | 06 |
| FND-25 | Dependency installation and caching are not bottlenecks | MEASURED | 06 |
| FND-26 | The CI environment is not pinned and differs from production's Python patch level | VERIFIED | 06 |
| FND-27 | Average cost per test rose from ≈0.55 s to ≈0.85 s while the suite doubled | MEASURED | 06 |
| FND-30 | Coverage is high and evenly spread | MEASURED | 08 |
| FND-31 | Six tests make no assertion | VERIFIED | 08 |
| FND-32 | 489 tests rest on a single assertion (mostly benign) | VERIFIED | 08 |
| FND-33 | Mocks sit at the network edge, not inside the logic | VERIFIED | 08 |
| FND-34 | No flaky test observed | MEASURED | 08 |
| FND-35 | `--keepdb` is unsafe after any `TransactionTestCase` run | MEASURED | 10, 11 |
| FND-36 | No test exercises the inactive-account check on a still-valid token | MEASURED | 08 |
| FND-37 | The `Bearer` scheme is not pinned by a test carrying a valid token | MEASURED | 08 |
| FND-38 | `is_approved` is asserted only on its true side | MEASURED | 08 |

(FND-28 and FND-29 were not used.)

## Where everything is

| Document | Content |
|---|---|
| [01](01-audit-scope-and-methodology.md) | Scope, rules, method, evidence labels |
| [02](02-current-test-architecture.md) | Current architecture, base classes, pyramid |
| [03](03-test-inventory.md) | Inventory summary; all 2,090 tests in `data/test-inventory.csv` (55 required columns + 26 measured extras) |
| [04](04-dependency-and-traceability.md) | Dependencies and traceability, diagrams |
| [05](05-performance-baseline.md) | Baselines, phase separation, rankings, distributions |
| [06](06-ci-cd-analysis.md) | GitHub Actions history and workflow analysis |
| [07](07-duplication-and-redundancy.md) | Duplication analysis |
| [08](08-coverage-and-quality.md) | Coverage, assertion quality, mutation sample |
| [09](09-security-critical-tests.md) | Protected-test register |
| [10](10-parallel-readiness.md) | Isolation and parallel readiness |
| [11](11-optimization-experiments.md) | Experiments A–N |
| [12](12-target-architecture.md) | Proposed execution strategy, feasibility of 10/5/3 minutes |
| [13](13-optimization-roadmap.md) | Prioritized backlog and roadmap |
| [14](14-risk-register.md) | Risk register |
| [15](15-acceptance-and-rollback.md) | Acceptance criteria and rollback |
| [16](16-limitations-and-open-questions.md) | Limitations and open questions |
| [Arabic summary](Arabic-Executive-Summary.md) | ملخص تنفيذي بالعربية |
| `Test-Suite-Engineering-Audit.xlsx` / `.pdf` | Workbook and printable report |
| `data/`, `diagrams/`, `tools/` | Machine-readable data, Mermaid sources, reproducible utilities |
