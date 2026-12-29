# 13 — Optimization roadmap and prioritized backlog

**Nothing in this document has been implemented.** It is the proposal for the phases that follow this audit.
The machine-readable backlog with all twenty fields per recommendation (problem, evidence, root cause, affected
test IDs and files, solution, dependencies, saving, confidence, effort, complexity, security and regression
risk, business impact, priority, acceptance, validation, rollback) is `data/optimization-backlog.csv`; this
document presents it by phase.

## 13.1 Prioritization method

`Priority score = (Benefit + Quality value) × Confidence factor × 10 ÷ (Effort + Risk)`

| Factor | Scale | How it is assigned |
|---|---|---|
| Benefit | 0–5 | Share of the run it removes, from the measurement: 5 ≥ 25 %, 4 ≥ 10 %, 3 ≥ 4 %, 2 ≥ 1 %, 1 < 1 %, 0 none |
| Quality value | 0–3 | What it adds to the suite's ability to find faults or stay trustworthy, independent of speed |
| Confidence factor | 1.0 / 0.7 / 0.4 | Saving or defect MEASURED on this suite / ESTIMATED from a measurement / theoretical or unverified |
| Effort | 1–5 | 1 ≤ half a day, 2 ≤ 2 days, 3 ≤ 1 week, 4 ≤ 2 weeks, 5 more |
| Risk | 1–5 | Regression and security risk of the change itself (14) |

The score orders work inside the phases; the phases are ordered by dependency (fixtures before parallelism
would also work, but Phase 1 unblocks both).

## 13.2 Ranked overview

| Rank | ID | Title | Phase | Score | Expected saving | Evidence | Effort | Regression risk |
|---|---|---|---|---|---|---|---|---|
| 1 | R-26 | Fix the order-dependent test and reset the active language between tests | Phase 1 | 20.0 | None by itself; unblocks R-10 | NOT APPLICABLE | 0.25 day | None: the assertion is unchanged |
| 2 | R-01 | Test-only fast password hasher | Phase 1 | 16.7 | 573.6 s of 2,023.1 s (−28.4 %) MEASURED in a paired run; ≈ −350 to −540 s on CI runners (ESTIMATED from the CI range 1,239–1,899 s) | MEASURED | 0.5 day | Low: no test asserts on the hash format (EXP-A, 0 failures) |
| 3 | R-02 | Guard test: production keeps PBKDF2 and the default storage | Phase 1 | 15.0 | None (protection) | NOT APPLICABLE | 0.5 day | None |
| 4 | R-16 | Keep the full suite as the mandatory gate before build and deploy | Phase 5 | 15.0 | None now | NOT APPLICABLE | 0 | None |
| 5 | R-19 | Record runner hardware in the test job | Phase 1 | 10.0 | None (observability) | NOT APPLICABLE | 0.25 day | None |
| 6 | R-12 | Scheduled weekly run: shuffled order, serial, coverage, mutation sample | Phase 3 | 10.0 | None (moves quality checks off the PR path) | NOT APPLICABLE | 1 day | None |
| 7 | R-13 | Add the three tests the mutation sample showed missing; make the six assertion-free tests explicit | Phase 4 | 10.0 | None | NOT APPLICABLE | 1 day | None |
| 8 | R-25 | Document test conventions in CLAUDE.md | Phase 6 | 10.0 | None (prevents regression) | NOT APPLICABLE | 0.25 day | None |
| 9 | R-10 | Run the suite with --parallel in CI (tblib installed for readable failures) | Phase 3 | 8.8 | 1439 s of 1958 s (-73.5 %) at 4 workers, MEASURED here; with R-01 as well: 393 s total (-79.9 %), MEASURED. CI: ESTIMATED 2.5×–3.8× (L-16) | MEASURED on the 4-core audit container; ESTIMATED for GitHub runners | 1–2 days | Low–Medium: RSK-06, RSK-10; no concurrency failure observed … |
| 10 | R-23 | Stop re-running inherited tests: extract helpers from concrete test classes into test-less bases | Phase 2 | 7.5 | 82.4 s (4.1 %) MEASURED as the cost of the 98 executions; less after R-01 | MEASURED | 1 day | Low; see Q-04 |
| 11 | R-09 | Per-run and per-worker DATA_DIR for tests, removed afterwards | Phase 3 | 7.5 | None in time; prerequisite for safe parallelism and removes disk growth | NOT APPLICABLE | 1 day | Low; 15 tests override DATA_DIR themselves and must keep … |
| 12 | R-17 | Cancel superseded pull-request runs | Phase 1 | 7.0 | No change per run; removes whole superseded runs (≈20–30 runner-minutes each) | ESTIMATED | 0.5 day | Low: must not cancel workflow_dispatch |
| 13 | R-20 | Performance budgets on counts, not seconds | Phase 6 | 6.7 | None (prevents regression) | NOT APPLICABLE | 1 day | None |
| 14 | R-21 | Lock dependencies for CI and the Docker image | Phase 5 | 5.0 | None | NOT APPLICABLE | 1 day | Low |
| 15 | R-03 | Create immutable accounts once per class (setUp → setUpTestData) in BatchTestCase and McpTestCase | Phase 2 | 4.7 | Without R-01: 225 s of the sitemcp subset (−28.4 %, MEASURED) — the same seconds R-01 removes. With R-01 already in place: 6.1 s of 352.8 s (-1.7 %, … | MEASURED on sitemcp (828 tests); ESTIMATED for the suite | 2–3 days | Medium: a test relying on a fresh user row would now see … |
| 16 | R-08 | Dedicated serial group for migration tests | Phase 3 | 4.7 | None by itself; bounds the longest shard | ESTIMATED | 0.5 day | Low |
| 17 | R-11 | Shard the suite across a job matrix | Phase 5 | 4.7 | Longest shard ≈379.1 s at 4 shards with R-01 (ESTIMATED); not additive with R-10 — an alternative or a complement | ESTIMATED (LPT packing of measured class totals) | 2–3 days | Medium: a module missing from every shard would silently … |
| 18 | R-15 | Run the existing Playwright homepage script as a CI job | Phase 4 | 4.2 | Adds ≈1–2 min in a parallel job (ESTIMATED) | ESTIMATED | 1–2 days | Low; risk of flakiness if made blocking early |
| 19 | R-24 | Lower log volume during tests | Phase 6 | 4.0 | Unverified (expected <1 %) | UNVERIFIED OPPORTUNITY | 0.25 day | Low |
| 20 | R-06 | Reduce class-fixture rebuilds (seed_site / Fixture.build once per many small classes) | Phase 2 | 3.0 | Ceiling 201.4 s (all four fixtures, hashing included); realistic 60–100 s after R-01 (ESTIMATED: R-01 already removes 108 s of it) | ESTIMATED | 3–4 days | Medium for (b): grouping classes changes test identifiers |
| 21 | R-14 | Unit-level tests for pure functions (formatting, validation, URL/address checks) | Phase 4 | 2.7 | ≤ 15.7 s (the 12 classes' total); in practice a few seconds (THEORETICAL) | THEORETICAL | 1 day | Low: SimpleTestCase forbids queries, so a mistake fails … |
| 22 | R-18 | Skip the test job for documentation-only changes | Phase 5 | 2.3 | One full run per documentation-only PR | ESTIMATED | 0.5 day | Low |
| 23 | R-04 | Move other immutable per-test rows to class fixtures (UnpublicationTestCase, AlbumUploadTests, RoleTestCase) | Phase 2 | 2.0 | Up to ≈120 s: the 123.0 s of non-hash setUp time in UnpublicationTestCase is the ceiling (THEORETICAL until tried) | THEORETICAL | 2 days | Medium (RSK-01) |
| 24 | R-05 | Cheaper image work in core.tests (renditions); memoise synthetic image bytes | Phase 2 | 1.6 | (b) ≈1 s MEASURED (negligible). (a) UNVERIFIED: at most a part of the 67.6 s of rendition generation in core.tests | MEASURED for (b) on sitemcp; UNVERIFIED for (a) | 1–2 days | Low–Medium: tests asserting rendition sizes and EXIF … |
| 25 | R-07 | Review each TransactionTestCase for necessity (no conversion without proof) | Phase 2 | 1.0 | Unverified; the flush itself is only 15.4 s — the cost is the rebuild, addressed by R-01/R-06 | UNVERIFIED OPPORTUNITY | 2 days | High |
| 26 | R-22 | Dedicated self-hosted runner | Phase 5 | 0.4 | Unverified; variance reduction only | UNVERIFIED OPPORTUNITY | > 1 week + ongoing | Medium |

```mermaid
flowchart LR
  subgraph P1["Phase 1 — quick wins"]
    R26["R-26 fix order-dependent test"]
    R01["R-01 fast hasher (measured −28 %)"]
    R02["R-02 guard test: production keeps PBKDF2"]
    R17["R-17 cancel superseded PR runs"]
    R19["R-19 record runner CPU"]
  end
  subgraph P2["Phase 2 — fixtures"]
    R03["R-03 accounts once per class"]
    R23["R-23 stop 98 inherited re-runs"]
    R06["R-06 fewer fixture rebuilds"]
    R04["R-04 other setUp work"]
    R05["R-05 cheaper image work"]
    R07["R-07 TransactionTestCase review"]
  end
  subgraph P3["Phase 3 — parallel readiness"]
    R09["R-09 per-worker DATA_DIR + cleanup"]
    R10["R-10 --parallel + tblib (measured 3.8×)"]
    R08["R-08 migration group isolated"]
    R12["R-12 weekly serial + shuffled run"]
  end
  subgraph P4["Phase 4 — test architecture"]
    R13["R-13 missing test for surviving mutant"]
    R14["R-14 unit level for new logic"]
    R15["R-15 Playwright job"]
  end
  subgraph P5["Phase 5 — CI infrastructure"]
    R16["R-16 full suite stays the gate"]
    R11["R-11 sharding (optional)"]
    R21["R-21 lock dependencies"]
    R18["R-18 docs-only paths"]
  end
  subgraph P6["Phase 6 — governance"]
    R20["R-20 budgets on counts"]
    R25["R-25 conventions in CLAUDE.md"]
  end
  R01 --> R02
  R26 --> R10
  R09 --> R10
  R01 --> R03
  R06 --> R05
  R10 --> R11
  R10 --> R12
  R01 --> R20
  P1 --> P2 --> P3 --> P4 --> P5 --> P6
```

## 13.3 Phase 1 — Low-risk quick wins

**Goal.** Remove the largest verified cost and the one known isolation defect with changes of a few lines each. **How.** Each item is its own small pull request; none touches a test assertion. **Indicative effort:** ≈1.5 days.

### R-26 — Fix the order-dependent test and reset the active language between tests

| | |
|---|---|
| Status | Recommended (prerequisite of R-10) |
| Problem | WorkingHoursValidationTests.test_every_weekday_is_offered_saturday_first fails whenever the previous test in the same process ended on an Arabic request; this aborted --parallel runs. |
| Evidence | FND-18 (10): PAR4 run, reproduced serially with two tests plus a passing control |
| Root cause | The test compares a lazily translated label with an English literal without activating English; LocaleMiddleware leaves the last request's language active in the test process |
| Affected tests | 1 tests: T0493 |
| Affected files | core/test_contact_hours.py; optionally a shared base class or test runner |
| Proposed solution | Read the label inside `translation.override('en')`. Additionally deactivate translations in a common tearDown (or runner hook) so no test inherits a language from its predecessor. |
| Dependencies | None |
| Expected time saving | None by itself; unblocks R-10 (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 0.25 day / Low |
| Security risk | None |
| Regression risk | None: the assertion is unchanged |
| Business impact | Removes the one known obstacle to parallel execution |
| Priority | score 20.0, rank 1 of 26 |
| Acceptance criteria | The two-test reproduction in 10 §10.1 passes; --parallel 4 run is green |
| Validation | The reproduction command; one parallel run |
| Rollback | Revert |

### R-01 — Test-only fast password hasher

| | |
|---|---|
| Status | Recommended |
| Problem | Every user created or logged in by a test is hashed with production PBKDF2-SHA256 at 1,000,000 iterations (168.5 ms each); 3,654 hashes per run. |
| Evidence | FND-01; 05 §5.3; EXP-A: 2,023.1 s → 1,449.5 s with all 2,090 tests passing |
| Root cause | opal/settings.py does not override PASSWORD_HASHERS for test runs, although it already switches two other settings on 'test' in sys.argv |
| Affected tests | 883 tests: T0031–T0086, T0088–T0104, T0118–T0207, T0333, T0336, T0342, T0346–T0347, T0354, T0365–T0367, T0437, T0603, T0607–T0608, T0612–T0619, T0621–T0623, T0625–T0626, T0642, T0715–T0721, T0725–T0727, T0731–T0732, T0797, T0813, T0820, T0837, T0882–T0884, T0979–T0990, T1018, T1026–T1034, T1054–T1068, T1146, T1161, T1234, T1256–T1277, T1302–T1304, T1325–T1336, T1339, T1341, T1343–T1345, T1352–T1361, T1366–T1368, T1370–T1390, … (full list: test-inventory.csv) |
| Affected files | opal/settings.py (test branch only) |
| Proposed solution | Inside the existing `if 'test' in sys.argv` branch set PASSWORD_HASHERS to a fast hasher first (MD5PasswordHasher) followed by the defaults. No test file changes. |
| Dependencies | R-02 in the same pull request |
| Expected time saving | 573.6 s of 2,023.1 s (−28.4 %) MEASURED in a paired run; ≈ −350 to −540 s on CI runners (ESTIMATED from the CI range 1,239–1,899 s) (MEASURED) |
| Confidence / effort / complexity | High / 0.5 day / Low |
| Security risk | Low once R-02 exists (fast hasher must never be active outside tests) |
| Regression risk | Low: no test asserts on the hash format (EXP-A, 0 failures) |
| Business impact | Largest single reduction in feedback time |
| Priority | score 16.7, rank 2 of 26 |
| Acceptance criteria | AC-1…AC-9; 2,090 pass; PBKDF2 hash calls per run fall from 3,654 to 0; guard test R-02 passes |
| Validation | Full run on PostgreSQL 17; audit_runner.py hash counters; mutation_sample.py |
| Rollback | Revert the settings lines |

### R-02 — Guard test: production keeps PBKDF2 and the default storage

| | |
|---|---|
| Status | Recommended |
| Problem | Once tests use a fast hasher, no test would notice if the fast hasher (or any test-only setting) leaked into production configuration. |
| Evidence | RSK-02, RSK-11; five existing tests already import settings in a subprocess with a controlled environment |
| Root cause | Test-only configuration lives in the production settings module |
| Affected tests | None existing; adds 1–2 tests |
| Affected files | core/tests.py or a new core/test_settings.py |
| Proposed solution | A subprocess test that imports opal.settings without 'test' in argv and asserts PASSWORD_HASHERS[0] is PBKDF2PasswordHasher and STORAGES['default'] is unchanged; a second asserting the fast hasher is active only under test. |
| Dependencies | None; ships with R-01 |
| Expected time saving | None (protection) (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 0.5 day / Low |
| Security risk | Reduces risk |
| Regression risk | None |
| Business impact | Makes R-01 safe |
| Priority | score 15.0, rank 3 of 26 |
| Acceptance criteria | Test fails if PASSWORD_HASHERS in the non-test branch is altered (demonstrated once by a deliberate local mutation) |
| Validation | Run the new test with and without the R-01 lines |
| Rollback | Delete the test (not advised) |

### R-19 — Record runner hardware in the test job

| | |
|---|---|
| Status | Recommended |
| Problem | Identical commits take 1.05×–1.43× as long from one run to the next and the cause cannot be observed. |
| Evidence | FND-20, L-08 |
| Root cause | Job log does not print CPU model or core count |
| Affected tests | None |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | One step: `lscpu | head -20; nproc; free -m`. |
| Dependencies | Workflow change approval |
| Expected time saving | None (observability) (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 0.25 day / Low |
| Security risk | None |
| Regression risk | None |
| Business impact | Turns an inference into a measurement; needed to judge R-10/R-11 |
| Priority | score 10.0, rank 5 of 26 |
| Acceptance criteria | CPU model and core count visible in every test-job log |
| Validation | Read one log |
| Rollback | Delete the step |

### R-17 — Cancel superseded pull-request runs

| | |
|---|---|
| Status | Recommended |
| Problem | Every push to a pull-request branch starts a full run and earlier runs of the same branch continue to completion. |
| Evidence | FND-23 (06): 105 pull-request runs over 31 branches, no concurrency group |
| Root cause | Workflow has no `concurrency` key |
| Affected tests | None (workflow change) |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | `concurrency: {group: test-${{ github.ref }}, cancel-in-progress: ${{ github.event_name == 'pull_request' }}}` so that only pull-request runs are cancelled, never a deployment dispatch. |
| Dependencies | Needs approval: CLAUDE.md rule 2 restricts changes to the deploy workflow's triggers |
| Expected time saving | No change per run; removes whole superseded runs (≈20–30 runner-minutes each) (ESTIMATED) |
| Confidence / effort / complexity | High / 0.5 day / Low |
| Security risk | None |
| Regression risk | Low: must not cancel workflow_dispatch |
| Business impact | Faster queue, less waiting on stale results |
| Priority | score 7.0, rank 12 of 26 |
| Acceptance criteria | A second push to a PR cancels the first run; a dispatch run is never cancelled |
| Validation | Two pushes in quick succession on a test PR |
| Rollback | Delete the key |

## 13.4 Phase 2 — Fixture and database optimization

**Goal.** Stop rebuilding identical fixtures; stop re-running inherited tests. **How.** One base class or one module per pull request, each validated with the count-based acceptance checks (15). **Indicative effort:** ≈8–12 days, spread.

### R-23 — Stop re-running inherited tests: extract helpers from concrete test classes into test-less bases

| | |
|---|---|
| Status | Recommended (needs Q-03/Q-04) |
| Problem | 98 executions are identical re-runs because ten classes subclass a class that contains tests. |
| Evidence | FND-17 (07): fixture chain and settings overrides identical in all 57 groups |
| Root cause | Helper reuse by inheriting from a concrete TestCase |
| Affected tests | 98 tests: T0065–T0069, T0073–T0074, T0076–T0078, T0081–T0082, T0088–T0094, T0098, T0145–T0151, T0153, T0155–T0159, T0161–T0164, T0166–T0169, T0171, T0173–T0176, T0178–T0179, T0181–T0183, T0186, T0189, T0191–T0195, T0199–T0203, T0206–T0207, T0741–T0742, T0744–T0750, T0752–T0754, T1183–T1185, T1375–T1378, T1380, T1407–T1411, T1897–T1901, T1903, T1905–T1906 |
| Affected files | core/test_album_admin.py, core/tests.py, sitecontent/tests/test_migrations.py, sitemcp/tests/test_review_findings.py, sitemcp/tests/test_albums_compat.py |
| Proposed solution | Introduce `…Base` classes (no test methods) holding setUp and helpers; siblings inherit from the base. |
| Dependencies | Explicit exception to AC-1: executed tests 2,090 → 1,992, distinct test functions unchanged |
| Expected time saving | 82.4 s (4.1 %) MEASURED as the cost of the 98 executions; less after R-01 (MEASURED) |
| Confidence / effort / complexity | High / 1 day / Low |
| Security risk | None: every distinct test still runs |
| Regression risk | Low; see Q-04 |
| Business impact | Removes pure waste and a source of confusion in test counts |
| Priority | score 7.5, rank 10 of 26 |
| Acceptance criteria | Set of distinct (defining class, method) pairs unchanged; the 98 removed identifiers listed in the PR; coverage totals identical |
| Validation | static_inventory.py diff; coverage run |
| Rollback | Revert |

### R-03 — Create immutable accounts once per class (setUp → setUpTestData) in BatchTestCase and McpTestCase

| | |
|---|---|
| Status | Recommended |
| Problem | BatchTestCase.setUp creates three users, a group and permissions for each of 512 tests; McpTestCase adds an OAuth client and token per test. |
| Evidence | FND-03; 05 §5.6 top setUp table; EXP-B/C: sitemcp subset 791.3 s → 566.4 s (-28.4 %), PBKDF2 calls 2,566 → 1,219, 828 tests OK |
| Root cause | Fixtures that no test mutates destructively are built per test |
| Affected tests | 804 tests: T0031–T0082, T0088–T0104, T0118–T0207, T0882–T0884, T0979–T0990, T1026–T1034, T1054–T1068, T1256–T1277, T1302–T1304, T1344, T1352–T1361, T1366–T1368, T1370–T1390, T1393–T1396, T1403–T1416, T1429–T1430, T1450–T1451, T1523–T1592, T1600–T1670, T1679–T1707, T1717–T1731, T1742–T2071, T2077–T2079, T2085–T2090 |
| Affected files | sitemcp/tests/test_batches.py, sitemcp/tests/test_mcp.py, sitemcp/tests/test_publication.py, sitemcp/tests/test_unpublication.py, sitemcp/tests/test_permissions.py |
| Proposed solution | Move user/group/permission/client creation to setUpTestData (class atomic keeps isolation: Django re-copies class attributes per test). Keep per-test objects that tests mutate (batches, items) in setUp. One base class per pull request. |
| Dependencies | Independent of R-01, but most of its *time* saving overlaps R-01 (do not add them) |
| Expected time saving | Without R-01: 225 s of the sitemcp subset (−28.4 %, MEASURED) — the same seconds R-01 removes. With R-01 already in place: 6.1 s of 352.8 s (-1.7 %, MEASURED, EXP-A+B+D) plus 8,565 fewer SQL statements. Do not add to R-01 (MEASURED on sitemcp (828 tests); ESTIMATED for the suite) |
| Confidence / effort / complexity | Medium / 2–3 days / Medium |
| Security risk | None (assertions untouched) |
| Regression risk | Medium: a test relying on a fresh user row would now see class-shared state (RSK-01) |
| Business impact | Removes ≈50 % of SQL in sitemcp setUp; makes the suite cheaper independently of the hasher |
| Priority | score 4.7, rank 15 of 26 |
| Acceptance criteria | AC-1…AC-7; body-phase SQL count per test unchanged; passes --shuffle and --reverse |
| Validation | audit_runner.py profile diff per base class; static_inventory.py assertion diff |
| Rollback | Revert the pull request for that base class |

### R-06 — Reduce class-fixture rebuilds (seed_site / Fixture.build once per many small classes)

| | |
|---|---|
| Status | Recommended |
| Problem | setUpTestData runs 186 times at >1 s; AlbumsTestCase is built 40 times (85.5 s), ContentTestCase 31 times (50.5 s), core AlbumTestCase 32 times (38.3 s); 28 single-test classes cost 123.2 s. |
| Evidence | FND-04; 05 §5.6 shared fixtures |
| Root cause | One class per scenario or per review finding, each paying the full seeded-site fixture |
| Affected tests | 789 tests: T0031–T0207, T0210–T0323, T0851–T0881, T0885–T0978, T0991–T1025, T1035, T1038–T1053, T1069–T1076, T1088–T1180, T1192–T1255, T1290–T1301, T1305–T1343, T1345, T1417–T1428, T1431–T1522 |
| Affected files | sitemcp/tests/albums_base.py, sitemcp/tests/test_albums_acceptance.py, sitecontent/tests/base.py, core/test_albums.py |
| Proposed solution | (a) Make the fixture cheaper: avoid re-encoding the 20 seed images per build, bulk-create permissions. (b) Where classes differ only by scenario, group them under one class fixture. Do (a) first: it changes no test structure. |
| Dependencies | R-05 for the image part |
| Expected time saving | Ceiling 201.4 s (all four fixtures, hashing included); realistic 60–100 s after R-01 (ESTIMATED: R-01 already removes 108 s of it) (ESTIMATED) |
| Confidence / effort / complexity | Medium / 3–4 days / Medium |
| Security risk | None |
| Regression risk | Medium for (b): grouping classes changes test identifiers |
| Business impact | Largest remaining fixture cost after R-01/R-03 |
| Priority | score 3.0, rank 20 of 26 |
| Acceptance criteria | AC-1 (identifiers unchanged for option a); fixture builds per run reported and lower |
| Validation | audit_runner.py class-phase totals |
| Rollback | Revert |

### R-04 — Move other immutable per-test rows to class fixtures (UnpublicationTestCase, AlbumUploadTests, RoleTestCase)

| | |
|---|---|
| Status | Recommended |
| Problem | UnpublicationTestCase.setUp costs 1.79 s per test (109 tests, 194.6 s, 92 k SQL statements) to publish the same photographs again. |
| Evidence | 05 §5.6: top setUp operations |
| Root cause | Published-gallery state rebuilt for every test |
| Affected tests | 303 tests: T0031–T0038, T0041, T0051–T0062, T0064, T0066–T0072, T0078, T0080–T0087, T0099–T0104, T0118–T0123, T0125–T0144, T0146, T0148–T0149, T0151–T0152, T0154–T0155, T0158, T0161, T0164–T0167, T0169–T0174, T0179, T0183, T0186–T0187, T0189–T0193, T0195, T0198–T0202, T0207, T0342–T0368, T0882–T0884, T0979–T0990, T0994, T0997, T1026–T1034, T1054–T1068, T1256–T1262, T1302–T1304, T1344, T1391–T1392, T1429–T1435, T1439, … (full list: test-inventory.csv) |
| Affected files | sitemcp/tests/test_unpublication.py, core/test_album_admin.py, sitemcp/tests/test_permissions.py |
| Proposed solution | Build the published photographs once in setUpTestData; tests that unpublish run inside the per-test savepoint and are rolled back. |
| Dependencies | After R-03 (same files) |
| Expected time saving | Up to ≈120 s: the 123.0 s of non-hash setUp time in UnpublicationTestCase is the ceiling (THEORETICAL until tried) (THEORETICAL) |
| Confidence / effort / complexity | Medium / 2 days / Medium |
| Security risk | None |
| Regression risk | Medium (RSK-01) |
| Business impact | Second-largest fixture cost after hashing |
| Priority | score 2.0, rank 23 of 26 |
| Acceptance criteria | As R-03 |
| Validation | As R-03 |
| Rollback | Revert per class |

### R-05 — Cheaper image work in core.tests (renditions); memoise synthetic image bytes

| | |
|---|---|
| Status | Recommended (low priority) |
| Problem | 3,201 Wagtail renditions cost 86.5 s and 78 % of that (1,456 renditions, 67.6 s) is in one module, core.tests; image helpers re-encode identical synthetic images on every call. |
| Evidence | FND-16; EXP-D: memoising photo_bytes cut image encodes 2,518 → 1,962 and encode time by 0.9 s in sitemcp; EXP-E: in-memory storage gave +0.3 % (noise) and broke 22 tests |
| Root cause | Gallery tests render pages that generate responsive renditions from full-size synthetic photographs for every test; helpers are not memoised |
| Affected tests | 70 tests: T0653, T0657–T0658, T0660–T0662, T0673, T0676, T0685, T0700, T0702–T0712, T0714–T0715, T0720–T0724, T0727, T0733–T0734, T0736, T0741–T0753, T0757, T0765, T0768–T0769, T0775, T0779–T0781, T0783, T0788, T0796, T0798–T0800, T0806, T0809–T0810, T0812, T0815, T0830, T0832–T0833, T0838, T0841–T0842 |
| Affected files | core/tests.py (gallery fixtures), sitemcp/tests/test_batches.py (photo_bytes), core/test_visibility.py (jpeg, wagtail_image) |
| Proposed solution | (a) Build the photographs the gallery tests render once per class so their renditions are created once and reused inside the class transaction; use the smallest source image that still exercises the 'never enlarged' rule. (b) Memoise encoded bytes per (size, colour, format) in the helpers, returning a fresh BytesIO each call. Do NOT switch to in-memory media storage (EXP-E: no gain, 22 tests fail). |
| Dependencies | R-06 (same fixtures) |
| Expected time saving | (b) ≈1 s MEASURED (negligible). (a) UNVERIFIED: at most a part of the 67.6 s of rendition generation in core.tests (MEASURED for (b) on sitemcp; UNVERIFIED for (a)) |
| Confidence / effort / complexity | Low / 1–2 days / Medium |
| Security risk | None |
| Regression risk | Low–Medium: tests asserting rendition sizes and EXIF stripping must keep real images |
| Business impact | Small |
| Priority | score 1.6, rank 24 of 26 |
| Acceptance criteria | AC-1…AC-7; renditions and image encodes per run lower; rendition-size and EXIF tests unchanged |
| Validation | audit_runner.py rend/pil counters |
| Rollback | Revert the helper/fixture |

### R-07 — Review each TransactionTestCase for necessity (no conversion without proof)

| | |
|---|---|
| Status | Recommended (review only) |
| Problem | 119 TransactionTestCase tests are 5.7 % of tests and 33 % of test time; each rebuilds the site after a TRUNCATE flush. |
| Evidence | FND-06; 02 §2.3 |
| Root cause | Real commits are needed for threads, on_commit and migrations — in nearly every case legitimately |
| Affected tests | 119 tests: T0023, T0208–T0209, T0495–T0508, T0530–T0532, T0569, T0625–T0626, T0630–T0634, T0882–T0884, T0979–T0990, T1026–T1034, T1054–T1068, T1181–T1188, T1256–T1262, T1302–T1304, T1344, T1391–T1392, T1429–T1430, T1671–T1678, T1778, T1889–T1906, T1968–T1969 |
| Affected files | core/test_contact_migrations.py, sitecontent/tests/test_*concurrency.py, sitecontent/tests/test_transactions.py, sitemcp/tests/test_migrations.py and others |
| Proposed solution | For each of the 28 classes record why it needs real commits. Candidates for change are only tests that neither start threads, nor migrate, nor assert on_commit — the audit found none with confidence. Consider cheaper rebuild after flush (R-06a) rather than conversion. |
| Dependencies | R-06 |
| Expected time saving | Unverified; the flush itself is only 15.4 s — the cost is the rebuild, addressed by R-01/R-06 (UNVERIFIED OPPORTUNITY) |
| Confidence / effort / complexity | Low / 2 days / High |
| Security risk | High if done wrongly: these tests prove locking and atomicity |
| Regression risk | High |
| Business impact | Documentation value; little time |
| Priority | score 1.0, rank 25 of 26 |
| Acceptance criteria | A written justification per class; no behaviour change |
| Validation | Review |
| Rollback | Not applicable |

## 13.5 Phase 3 — Parallel execution readiness

**Goal.** Use the idle cores safely and keep verifying order independence. **How.** Needs Omar's explicit approval for workflow edits (CLAUDE.md rule 2 covers triggers and secrets; the test command is changed here, not triggers). **Indicative effort:** ≈4–6 days.

### R-12 — Scheduled weekly run: shuffled order, serial, coverage, mutation sample

| | |
|---|---|
| Status | Recommended |
| Problem | Order independence, coverage and fault detection were verified once by this audit and are not checked continuously. |
| Evidence | 10 (shuffle/reverse clean), 08 |
| Root cause | Only one workflow, one mode |
| Affected tests | 2090 tests: T0001–T2090 |
| Affected files | new .github/workflows/quality.yml |
| Proposed solution | `schedule:` weekly — `--shuffle` with the run number as seed, one serial run, coverage with thresholds at today's values, tools/mutation_sample.py. Informational first, blocking for coverage once stable. |
| Dependencies | New workflow needs approval |
| Expected time saving | None (moves quality checks off the PR path) (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 1 day / Low |
| Security risk | Improves detection |
| Regression risk | None |
| Business impact | Keeps the evidence of this audit current |
| Priority | score 10.0, rank 6 of 26 |
| Acceptance criteria | Workflow runs weekly and publishes a summary |
| Validation | First scheduled run |
| Rollback | Delete the workflow |

### R-10 — Run the suite with --parallel in CI (tblib installed for readable failures)

| | |
|---|---|
| Status | Recommended after R-26 (measured: one order-dependent test is the only failure) |
| Problem | The suite uses one core of a multi-core runner (75 % of one core; the other cores idle). |
| Evidence | FND-02, FND-13; EXP-I: --parallel 2: 899.6 s (2.18×); --parallel 4: 518.5 s (3.78×); --parallel auto: 504.9 s (3.88×); without tblib the run aborts with the pickle error; with tblib the only failure is FND-18 |
| Root cause | `manage.py test --noinput` is serial; tblib is not installed so a failure in a worker cannot be reported |
| Affected tests | 2090 tests: T0001–T2090 |
| Affected files | .github/workflows/deploy.yml (flag), requirements-dev or workflow pip step (tblib) |
| Proposed solution | `python manage.py test --noinput --parallel 4` with tblib available in the test job only. Keep a weekly serial run (R-12). |
| Dependencies | R-26 (required), R-09 (recommended); workflow approval |
| Expected time saving | 1439 s of 1958 s (-73.5 %) at 4 workers, MEASURED here; with R-01 as well: 393 s total (-79.9 %), MEASURED. CI: ESTIMATED 2.5×–3.8× (L-16) (MEASURED on the 4-core audit container; ESTIMATED for GitHub runners) |
| Confidence / effort / complexity | Medium / 1–2 days / Medium |
| Security risk | None |
| Regression risk | Low–Medium: RSK-06, RSK-10; no concurrency failure observed in four parallel runs |
| Business impact | Largest lever after R-01 |
| Priority | score 8.8, rank 9 of 26 |
| Acceptance criteria | Ten consecutive green parallel runs on CI, zero re-runs; same 2,090 outcomes as serial |
| Validation | collect_runs.py on CI logs |
| Rollback | Remove the flag |

### R-09 — Per-run and per-worker DATA_DIR for tests, removed afterwards

| | |
|---|---|
| Status | Recommended |
| Problem | All tests write media and private batch files under one DATA_DIR that is never cleaned (≈12,000 files / ≈499 MB per run); parallel workers would share it. |
| Evidence | FND-10, FND-11 (10) |
| Root cause | No test-time MEDIA_ROOT; paths derive from DATA_DIR at import |
| Affected tests | 1049 tests: T0002–T0003, T0022, T0024–T0025, T0027–T0028, T0031–T0040, T0042–T0049, T0051, T0060, T0062–T0080, T0082, T0088–T0094, T0096–T0097, T0099–T0104, T0118–T0152, T0154–T0162, T0166–T0176, T0178–T0184, T0187–T0204, T0207–T0223, T0225, T0227–T0232, T0234–T0249, T0251–T0257, T0259–T0288, T0292, T0294–T0323, T0325, T0334–T0335, T0342–T0368, T0377–T0400, T0426, T0434, T0443, T0451, T0462, T0464, T0483, T0509–T0510, … (full list: test-inventory.csv) |
| Affected files | opal/settings.py (test branch) or a test runner subclass |
| Proposed solution | Under test, point DATA_DIR/MEDIA_ROOT at a temporary directory created by the runner, suffixed per parallel worker (Django's `setup_worker_connection`/`_init_worker` hook or `os.getpid()`), and delete it at teardown. |
| Dependencies | Before R-10 |
| Expected time saving | None in time; prerequisite for safe parallelism and removes disk growth (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 1 day / Medium |
| Security risk | None |
| Regression risk | Low; 15 tests override DATA_DIR themselves and must keep working |
| Business impact | Enables Phase 3 |
| Priority | score 7.5, rank 11 of 26 |
| Acceptance criteria | No file left under the configured DATA_DIR after a run; two workers never write the same path |
| Validation | File count before/after; PARn runs |
| Rollback | Revert |

### R-08 — Dedicated serial group for migration tests

| | |
|---|---|
| Status | Recommended with R-10/R-11 |
| Problem | Migration tests (39 TransactionTestCase tests in 8 classes, ≈300–340 s) rewrite the schema of the database they run in. |
| Evidence | FND-06; 10; shard model |
| Root cause | MigrationExecutor changes shared schema state for the duration of a test |
| Affected tests | 34 tests: T0023, T0208–T0209, T0495–T0508, T0569, T0630–T0634, T1181–T1188, T1676–T1678 |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | Under --parallel each worker has its own database clone, so no change is needed if EXP-I is clean; under sharding give these classes their own shard so that their length does not unbalance the others. |
| Dependencies | R-10 or R-11 |
| Expected time saving | None by itself; bounds the longest shard (ESTIMATED) |
| Confidence / effort / complexity | Medium / 0.5 day / Low |
| Security risk | None |
| Regression risk | Low |
| Business impact | Predictable shard times |
| Priority | score 4.7, rank 16 of 26 |
| Acceptance criteria | Migration tests run exactly once per workflow |
| Validation | Test-count reconciliation across shards (sum = 2,090) |
| Rollback | Merge the shard back |

## 13.6 Phase 4 — Test architecture restructuring

**Goal.** Close the quality gaps the audit found; bring the browser test into CI. **How.** Adds tests; removes none. **Indicative effort:** ≈4–6 days.

### R-13 — Add the three tests the mutation sample showed missing; make the six assertion-free tests explicit

| | |
|---|---|
| Status | Recommended |
| Problem | Six tests contain no assertion call; 5 of 20 sampled mutants survived. |
| Evidence | FND-31, FND-36, FND-37, FND-38; 08 §8.4–8.5 |
| Root cause | Implicit must-not-raise tests; three single-mutant survivors are genuine gaps (M06: deactivated account's token accepted; M18: unapproved photograph counted as approved (predicate); M20: non-Bearer authorization scheme accepted); M11 and M12 survive singly only because they are redundant checks, and are killed together |
| Affected tests | 6 tests: T0256, T0396–T0397, T0448, T0611, T1432 |
| Affected files | sitemcp/tests/test_oauth.py, core/test_visibility.py, core/test_albums.py, core/test_brand_video.py, core/test_contact.py, sitemcp/tests/test_albums_final_review.py |
| Proposed solution | (1) FND-36: token of a user deactivated with queryset.update(is_active=False) is refused while the token row is still un-revoked. (2) FND-37: `Basic <valid token>` and `Token <valid token>` are refused. (3) FND-38: is_approved() is false for an unapproved photograph. (4) Add the assertion each of the six assertion-free test names promises. Leave the redundant ownership checks M11/M12 in place. |
| Dependencies | None |
| Expected time saving | None (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 1 day / Low |
| Security risk | Improves |
| Regression risk | None |
| Business impact | Closes verified gaps |
| Priority | score 10.0, rank 7 of 26 |
| Acceptance criteria | No test without an assertion; mutants M06, M18, M20 killed; M11+M12 still killed together |
| Validation | static_inventory.py; mutation_sample.py |
| Rollback | Not needed |

### R-15 — Run the existing Playwright homepage script as a CI job

| | |
|---|---|
| Status | Recommended (non-blocking first) |
| Problem | The only browser-level check (tests/browser/homepage_dialogs.js) is not executed by CI. |
| Evidence | FND-07; the commit audited fixed a homepage dialog bug that only a browser shows |
| Root cause | No browser job in the workflow |
| Affected tests | tests/browser/homepage_dialogs.js (not in the Django inventory) |
| Affected files | .github/workflows/deploy.yml or quality.yml; tests/browser/ |
| Proposed solution | Job: start the app against the PostgreSQL service with tests/browser/fixture.py, run the script headless. Informational until stable for ten runs. |
| Dependencies | Workflow approval |
| Expected time saving | Adds ≈1–2 min in a parallel job (ESTIMATED) (ESTIMATED) |
| Confidence / effort / complexity | Medium / 1–2 days / Medium |
| Security risk | None |
| Regression risk | Low; risk of flakiness if made blocking early |
| Business impact | Covers the class of bug fixed in #69 |
| Priority | score 4.2, rank 18 of 26 |
| Acceptance criteria | Ten consecutive green runs before it becomes required |
| Validation | CI history |
| Rollback | Remove the job |

### R-14 — Unit-level tests for pure functions (formatting, validation, URL/address checks)

| | |
|---|---|
| Status | Optional |
| Problem | Only 23 tests run without the database; pure logic is tested through the full stack. |
| Evidence | FND-05; 116 TestCase tests issue no SQL of their own (19.3 s) |
| Root cause | Convention: everything inherits TestCase |
| Affected tests | 116 tests: T0004, T0324, T0327–T0328, T0330–T0332, T0369–T0376, T0408, T0411, T0430, T0444, T0446–T0450, T0453, T0484, T0489–T0494, T0520, T0524–T0526, T0537, T0547, T0554, T0563–T0564, T0566–T0568, T0579, T0620, T0652, T0659, T0672, T0674–T0675, T0681–T0684, T0686–T0688, T0738, T0756, T0801, T0805, T0814, T0817–T0819, T0827, T0961, T1115–T1116, T1148, T1150–T1151, T1153, T1167–T1168, T1172, T1175, T1278–T1289, T1488, … (full list: test-inventory.csv) |
| Affected files | sitecontent/tests/test_formatting_audit.py, core/test_contact_hours.py and others |
| Proposed solution | Where a whole class issues no SQL, base it on SimpleTestCase (12 classes, 52 tests qualify today). New pure-logic tests start as SimpleTestCase. |
| Dependencies | None |
| Expected time saving | ≤ 15.7 s (the 12 classes' total); in practice a few seconds (THEORETICAL) (THEORETICAL) |
| Confidence / effort / complexity | Low / 1 day / Low |
| Security risk | None |
| Regression risk | Low: SimpleTestCase forbids queries, so a mistake fails loudly |
| Business impact | Marginal for speed; useful as a convention |
| Priority | score 2.7, rank 21 of 26 |
| Acceptance criteria | AC-1…AC-3 |
| Validation | Full run |
| Rollback | Revert |

## 13.7 Phase 5 — CI/CD infrastructure optimization

**Goal.** Only what is still needed after Phases 1–3 to reach the agreed target. **How.** Sharding is optional; the full gate stays. **Indicative effort:** ≈3–5 days if sharding is wanted.

### R-16 — Keep the full suite as the mandatory gate before build and deploy

| | |
|---|---|
| Status | Recommended (no change) |
| Problem | The deployment dispatch re-runs the suite on trees already tested on the pull request (≈30 min). |
| Evidence | FND-22 |
| Root cause | By design: test → build → deploy |
| Affected tests | 2090 tests: T0001–T2090 |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | Do not remove it. After Phases 1–3 it costs minutes instead of half an hour. Only later, and only with explicit approval, consider skipping when the tree hash equals a green run's (Q-02). |
| Dependencies | None |
| Expected time saving | None now (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 0 / Low |
| Security risk | Preserves the release gate |
| Regression risk | None |
| Business impact | Release safety |
| Priority | score 15.0, rank 4 of 26 |
| Acceptance criteria | `build` still `needs: test` |
| Validation | Workflow review |
| Rollback | Not applicable |

### R-21 — Lock dependencies for CI and the Docker image

| | |
|---|---|
| Status | Separate task (outside this audit's scope) |
| Problem | requirements.txt gives ranges; CI and the image resolve versions at build time, so the tested and the deployed set can differ between runs. |
| Evidence | FND-26; CLAUDE.md rule 6 |
| Root cause | No lock file |
| Affected tests | None |
| Affected files | requirements.txt (or a generated lock), Dockerfile, workflow |
| Proposed solution | Generate a fully pinned lock (pip-compile or `pip freeze` from a green run) used by both CI and the Dockerfile; update deliberately. |
| Dependencies | Operator decision (Q-06) |
| Expected time saving | None (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 1 day / Low |
| Security risk | Improves supply-chain control |
| Regression risk | Low |
| Business impact | Reproducible builds; rule 6 compliance |
| Priority | score 5.0, rank 14 of 26 |
| Acceptance criteria | CI and image install identical versions |
| Validation | pip freeze diff |
| Rollback | Restore ranges |

### R-11 — Shard the suite across a job matrix

| | |
|---|---|
| Status | Recommended after Phase 3 if the target is under ≈8 min |
| Problem | One job runs everything; even with --parallel the longest classes bound the run. |
| Evidence | Shard model (12): 4 shards → longest 522.4 s unchanged, 379.1 s with R-01; floor = largest class ≈177.0 s |
| Root cause | Single job |
| Affected tests | 2090 tests: T0001–T2090 |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | `strategy.matrix.shard: [1..N]`; each shard runs a fixed list of test labels (by module) balanced from measured class totals; a final job asserts that the shards' test counts sum to the discovered total. `build` needs all shards. |
| Dependencies | R-01, R-09; Q-01 |
| Expected time saving | Longest shard ≈379.1 s at 4 shards with R-01 (ESTIMATED); not additive with R-10 — an alternative or a complement (ESTIMATED (LPT packing of measured class totals)) |
| Confidence / effort / complexity | Medium / 2–3 days / Medium |
| Security risk | None |
| Regression risk | Medium: a module missing from every shard would silently not run — hence the count check |
| Business impact | Brings the gate towards 5 minutes |
| Priority | score 4.7, rank 17 of 26 |
| Acceptance criteria | Sum of shard test counts = discovery count, enforced; all shards required for build |
| Validation | Reconciliation job |
| Rollback | Collapse the matrix |

### R-18 — Skip the test job for documentation-only changes

| | |
|---|---|
| Status | Low priority |
| Problem | Pull requests that touch only Markdown run the full suite. |
| Evidence | FND-24 |
| Root cause | No paths filter |
| Affected tests | None |
| Affected files | .github/workflows/deploy.yml |
| Proposed solution | `paths-ignore: ['**.md', 'docs/**']` on pull_request only. If the test job becomes a required status check, use a no-op job with the same name instead, or the PR cannot merge. |
| Dependencies | Workflow approval |
| Expected time saving | One full run per documentation-only PR (ESTIMATED) |
| Confidence / effort / complexity | Medium / 0.5 day / Low |
| Security risk | Low: a doc path must never contain executable configuration |
| Regression risk | Low |
| Business impact | Minor |
| Priority | score 2.3, rank 22 of 26 |
| Acceptance criteria | A docs-only PR starts no test job; any other PR does |
| Validation | Two test PRs |
| Rollback | Delete the filter |

### R-22 — Dedicated self-hosted runner

| | |
|---|---|
| Status | Not recommended |
| Problem | GitHub-hosted runner speed varies. |
| Evidence | FND-20; 06 §6.4; EXP-N (not performed: external infrastructure) |
| Root cause | Shared hosted hardware |
| Affected tests | None |
| Affected files | — |
| Proposed solution | Not recommended: the repository is public, so a self-hosted runner would execute pull-request code; it must never share a host with the Coolify production server; it adds patching and isolation work. The measured cost is in the suite's fixtures, not in the infrastructure. |
| Dependencies | — |
| Expected time saving | Unverified; variance reduction only (UNVERIFIED OPPORTUNITY) |
| Confidence / effort / complexity | Low / > 1 week + ongoing / High |
| Security risk | High (RSK-12) |
| Regression risk | Medium |
| Business impact | Negative: maintenance burden |
| Priority | score 0.4, rank 26 of 26 |
| Acceptance criteria | — |
| Validation | — |
| Rollback | — |

## 13.8 Phase 6 — Continuous performance governance

**Goal.** Keep the gains: budgets on counts, conventions for new tests. **How.** Informational first, blocking once stable. **Indicative effort:** ≈2 days + routine.

### R-25 — Document test conventions in CLAUDE.md

| | |
|---|---|
| Status | Recommended |
| Problem | New tests copy the nearest existing pattern, including the expensive ones (users in setUp, subclassing concrete test classes). |
| Evidence | FND-03, FND-17, FND-27 |
| Root cause | Conventions are implicit |
| Affected tests | None |
| Affected files | CLAUDE.md |
| Proposed solution | Five lines: immutable fixtures in setUpTestData; never subclass a class that has tests; SimpleTestCase when no database is needed; TransactionTestCase only for threads/on_commit/migrations with a one-line reason; no mocks of permission or visibility code. |
| Dependencies | None |
| Expected time saving | None (prevents regression) (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 0.25 day / Low |
| Security risk | None |
| Regression risk | None |
| Business impact | Every future session follows it |
| Priority | score 10.0, rank 8 of 26 |
| Acceptance criteria | Section present |
| Validation | Review |
| Rollback | Revert |

### R-20 — Performance budgets on counts, not seconds

| | |
|---|---|
| Status | Recommended |
| Problem | Seconds vary 1.05×–1.43× between identical CI runs, so a time budget would be flaky; cost can creep back unnoticed. |
| Evidence | FND-20, FND-27 (mean cost per test rose from ≈0.55 s to ≈0.85 s) |
| Root cause | No governance of test cost |
| Affected tests | 2090 tests: T0001–T2090 |
| Affected files | docs + scheduled workflow |
| Proposed solution | In the weekly run record and compare: PBKDF2 calls (budget 0 after R-01), SQL statements per test (median/95th), class-fixture builds, image encodes, test count. Alert on >10 % growth. |
| Dependencies | R-12 |
| Expected time saving | None (prevents regression) (NOT APPLICABLE) |
| Confidence / effort / complexity | High / 1 day / Low |
| Security risk | None |
| Regression risk | None |
| Business impact | Keeps the gains |
| Priority | score 6.7, rank 13 of 26 |
| Acceptance criteria | Budget file in the repository; weekly report compares against it |
| Validation | First report |
| Rollback | Delete |

### R-24 — Lower log volume during tests

| | |
|---|---|
| Status | Unverified idea |
| Problem | The test log contains thousands of INFO lines (page published/edited). |
| Evidence | Baseline logs; not profiled separately |
| Root cause | LOG_LEVEL default INFO under test |
| Affected tests | None |
| Affected files | workflow env (LOG_LEVEL=WARNING) |
| Proposed solution | Set LOG_LEVEL=WARNING for the test step only; confirm no test asserts on INFO logs (assertLogs sets its own level). |
| Dependencies | None |
| Expected time saving | Unverified (expected <1 %) (UNVERIFIED OPPORTUNITY) |
| Confidence / effort / complexity | Low / 0.25 day / Low |
| Security risk | None |
| Regression risk | Low |
| Business impact | Readable CI logs |
| Priority | score 4.0, rank 19 of 26 |
| Acceptance criteria | Same outcomes; shorter log |
| Validation | One paired run |
| Rollback | Remove the variable |

## 13.9 Suggested sequence of pull requests

1. **R-26** — fix the order-dependent test (test file only; unblocks parallel runs).
2. **R-01 + R-02** — fast hasher under test with its guard test (one pull request; the measured −28 %).
3. **R-17, R-19** — workflow hygiene (needs approval for workflow edits).
4. **R-23** — stop the 98 inherited re-runs (test files; executed count 2,090 → 1,992, distinct tests unchanged).
5. **R-03** — accounts per class, one base class per pull request, starting with `BatchTestCase` (measured).
6. **R-09 → R-10** — per-worker data directory, then `--parallel` with `tblib` in CI; observe ten green runs.
7. **R-13** — the missing test for the surviving mutant and the six assertion-free tests.
8. **R-12, R-20, R-25** — scheduled comprehensive run, count budgets, conventions in `CLAUDE.md`.
9. Remaining Phase 2 and Phase 4 items as capacity allows; **R-11** (sharding) only if the gate is still above
   the agreed target.

Each pull request follows the project rules: one task, tests on PostgreSQL 17 before push, the acceptance
checks of 15, Omar reviews and merges.

## 13.10 What is deliberately not proposed

Removing, skipping or merging protected tests; replacing PostgreSQL by a faster engine for tests; mocking
permissions, tokens, locks or migrations; a reduced merge gate; a self-hosted runner (R-22); in-memory media
storage (EXP-E); converting `TransactionTestCase` classes for speed (R-07 is a review, not a conversion).
