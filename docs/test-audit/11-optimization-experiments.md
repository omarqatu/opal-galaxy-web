# 11 — Controlled optimization experiments

Every experiment was run without changing a tracked file: through command-line flags, the out-of-tree
settings module `tools/audit_settings.py`, packages installed into an isolated directory, or — where a test
file had to be edited (EXP-B, EXP-D) — in a **disposable copy** of the checkout patched by
`tools/exp_fixture_patch.py`. The audited checkout stayed identical to commit `f6ad043`. All runs: PostgreSQL
17.12, same machine. Raw run data: `data/experiment-runs.csv`; records below: `data/optimization-experiments.csv`.

## 11.1 How to read the results

| Evidence class | Meaning |
|---|---|
| **Measured improvement** | The change was applied and the suite (or the stated subset) was executed; the number is a difference between two runs under the same conditions |
| **Extrapolated improvement** | Computed from measurements by a stated model (for example packing measured class durations into shards) |
| **Theoretical improvement** | An upper bound derived from the profile; the change itself was not executed |
| **Unverified opportunity** | An idea with no measurement behind it |

Comparisons are **paired**: runs that are compared ran under the same load (L-03). Percentages are relative to
the paired baseline named in each record, not always to the 1,958 s serial mean.

## 11.2 Overview — individual experiments

| ID | Experiment | Evidence class | Result | Failures introduced | Next action |
|---|---|---|---|---|---|
| EXP-A | Test-only fast password hashing | Measured improvement | -28.4 % (573.6 s) | 0 | Implement as R-01 + R-02 (Phase 1) |
| EXP-B | Shared setUpTestData fixtures (BatchTestCase accounts built once per class) | Measured improvement (subset); extrapolated for the suite | -28.4 % of the sitemcp subset (225.0 s) | 0 | R-03, one base class per pull request. NOT additive with EXP-A: almost all of this saving is hashing that R-01 also … |
| EXP-C | Reduced repeated user creation | Measured (same change as EXP-B, read as counts) | -52.5 % hash calls | 0 | The remaining 1,219 calls in sitemcp come from McpTestCase/RoleTestCase/UnpublicationTestCase set-up and from logins in … |
| EXP-D | Reusable immutable image bytes | Measured: negligible where tested; opportunity lies elsewhere | 0.9 s of encode time (≈0.1 % of the subset) | 0 | Hypothesis rejected for sitemcp. The suite's image cost is rendition generation in core.tests (67.6 s of 86.5 s, 05 … |
| EXP-E | In-memory test media storage | Measured: no improvement; rejected | +0.3 % (within run-to-run noise) | 22 (caused by the experiment, not by the suite) | Do not pursue. Storage saves cost 1.9 s per run — disk I/O is not a bottleneck (FND-02). Keep on-disk storage; isolate … |
| EXP-F | Reduced unnecessary database access | Unverified opportunity (analysis only) | Not measured as time | — | Do not optimise queries directly; fixture work (R-03, R-04, R-06) reduces statements as a side effect. Track statements … |
| EXP-G | More appropriate TestCase selection | Theoretical improvement | ≤ 0.8 % (theoretical ceiling) | — | Adopt as a convention for new tests (R-14, R-25); not worth a dedicated change |
| EXP-H | TransactionTestCase optimization | Unverified opportunity (analysis only) | None demonstrated | — | Keep as they are; isolate in their own worker/shard (R-08); make the post-flush rebuild cheaper via R-06; review per … |
| EXP-I | Parallel test execution | Measured improvement (audit container); extrapolated for GitHub runners | -73.5 % at 4 workers | 1 pre-existing order dependency exposed (FND-18); 0 caused by concurrency between workers | R-26 then R-10 (Phase 3) |
| EXP-J | Test sharding | Extrapolated improvement (model on measured class totals) | -74.2 % at 4 shards (extrapolated) | Not run | R-11 after Phase 3, only if --parallel in one job does not meet the target |
| EXP-K | Dependency caching | Measured (CI history): already effective | ≤ 10 s available (≈0.5 %) | — | No action (FND-25) |
| EXP-L | Local database reuse with --keepdb | Measured: small saving, and unsafe with this suite | −13.4 s of database setup per run (13.852 s → 0.474 s), a fixed amount whatever the label | 4 class-level errors in the second run: `AttributeError: 'NoneType' object has no … | Do not recommend --keepdb for this suite as it stands (FND-35). It is only safe for labels with no TransactionTestCase … |
| EXP-M | Test pyramid restructuring | Theoretical improvement | Not quantifiable without rewriting tests | — | Not recommended as a programme. New pure-logic tests should start at unit level (R-14, R-25) |
| EXP-N | Dedicated self-hosted runner architecture | Unverified opportunity (not performed) | Unknown | — | Not recommended (R-22) |

![Measured experiments](charts/experiments.png)

## 11.3 Cumulative results (measured together, never summed)

Savings of different experiments overlap — above all A (hashing) and B/C (creating fewer accounts, i.e. hashing
less). They are therefore **not added**. The only cumulative figures reported are those of runs in which the
changes were active together:

| ID | Combination | Result | Failures | Evidence class |
|---|---|---|---|---|
| EXP-A+B+D | Cumulative: fast hasher + shared accounts + memoised image bytes (sitemcp) | A alone: 770.6 s → 352.8 s (-54.2 %). A+B+D: 346.7 s (-55.0 % vs unchanged; -1.7 % vs A alone). SQL statements 247,209 → 238,644 | 0 | Measured (subset) |
| EXP-A+I | Cumulative: fast hasher + --parallel 4 (full suite) | 392.9 s; 2090 tests; FAILED (failures=1) (failure: test_every_weekday_is_offered_saturday_first) | 1 — the order-dependent test of FND-18, not caused by either change | Measured improvement (audit container) |

| Not measured together | Reason |
|---|---|
| A + B on the whole suite | B needs edits in several test base classes; measured on `sitemcp` only (L-13) |
| A + I + B | Would need the disposable copy under `--parallel`; estimated in 12 §12.5 by dividing the measured serial figure by the measured speed-up |
| J (sharding) with anything | Needs a CI job matrix; modelled only |

## 11.4 Experiment records

### EXP-A — Test-only fast password hashing

| Field | Record |
|---|---|
| Evidence class | Measured improvement |
| Hypothesis | Production PBKDF2 (1,000,000 iterations) accounts for about 30 % of the run; a fast hasher under test removes it without failing any test. |
| Baseline | P1: instrumented run of the unchanged suite, 2023.1 s, 3,654 PBKDF2 calls (615.5 s) |
| Controlled variable | PASSWORD_HASHERS only (MD5PasswordHasher first), set in the out-of-tree settings module tools/audit_settings.py; no file under opal/ touched |
| Method | Full suite, same instrumentation, run concurrently with P1 on the same machine (paired) |
| Actual measured result | 1449.5 s; 2,090 tests, OK; PBKDF2 calls 0; SQL statements 612,613 (unchanged: 612,634) |
| Percentage improvement | -28.4 % (573.6 s) |
| Tests affected | 883 tests hash in their own setUp or body (3,082 calls); 572 more calls happen in class fixtures; all 2,090 executed |
| Failures introduced | 0 |
| Coverage implications | None: same code paths; only the hasher differs |
| Security implications | The fast hasher must be unreachable outside test runs; needs guard test R-02. No test asserts on hash format or iteration count (all passed) |
| Implementation complexity | Low (settings lines) |
| Regression risk | Low |
| Confidence level | High |
| Recommended next action | Implement as R-01 + R-02 (Phase 1) |

### EXP-B — Shared setUpTestData fixtures (BatchTestCase accounts built once per class)

| Field | Record |
|---|---|
| Evidence class | Measured improvement (subset); extrapolated for the suite |
| Hypothesis | The three users, group and permissions that BatchTestCase.setUp builds for every test can be built once per class without any test noticing. |
| Baseline | X_copy_base: unchanged disposable copy, `sitemcp` label (828 tests), 791.3 s, 2,566 PBKDF2 calls, 247,174 SQL statements |
| Controlled variable | One edit in the COPY of sitemcp/tests/test_batches.py: account creation moved from setUp to setUpTestData (tools/exp_fixture_patch.py B). The audited checkout was not touched |
| Method | `manage.py test sitemcp` in each copy, instrumented, same wave of concurrent runs |
| Actual measured result | 566.4 s; 828 tests, OK; PBKDF2 calls 1,219; SQL statements 238,685 |
| Percentage improvement | -28.4 % of the sitemcp subset (225.0 s) |
| Tests affected | 512 tests inherit BatchTestCase; 828 executed |
| Failures introduced | 0 |
| Coverage implications | None observed: all assertions unchanged and passing |
| Security implications | None: no assertion, route or permission check changed |
| Implementation complexity | Medium (one base class; descendants call super().setUp()) |
| Regression risk | Medium: passes here, but a test relying on a freshly created user row would now see class-level objects (RSK-01) |
| Confidence level | High for sitemcp; Medium for other base classes |
| Recommended next action | R-03, one base class per pull request. NOT additive with EXP-A: almost all of this saving is hashing that R-01 also removes (see cumulative row) |

### EXP-C — Reduced repeated user creation

| Field | Record |
|---|---|
| Evidence class | Measured (same change as EXP-B, read as counts) |
| Hypothesis | Most user creations in the suite are repetitions of the same few accounts. |
| Baseline | X_copy_base: 2,566 PBKDF2 calls for 828 tests (3.1 per test) |
| Controlled variable | As EXP-B |
| Method | Count PBKDF2 calls and SQL statements, which are free of timing noise |
| Actual measured result | PBKDF2 calls 2,566 → 1,219 (-52.5 %); SQL statements 247,174 → 238,685 (-3.4 %) |
| Percentage improvement | -52.5 % hash calls |
| Tests affected | 512 |
| Failures introduced | 0 |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Medium |
| Regression risk | Medium |
| Confidence level | High |
| Recommended next action | The remaining 1,219 calls in sitemcp come from McpTestCase/RoleTestCase/UnpublicationTestCase set-up and from logins in test bodies: next targets of R-03/R-04 |

### EXP-D — Reusable immutable image bytes

| Field | Record |
|---|---|
| Evidence class | Measured: negligible where tested; opportunity lies elsewhere |
| Hypothesis | Memoising the synthetic JPEG produced by photo_bytes() removes a visible share of image-encoding time. |
| Baseline | X_copy_B: 2,518 image encodes, 4.43 s in the sitemcp subset |
| Controlled variable | photo_bytes() memoised per argument tuple in the COPY (tools/exp_fixture_patch.py D), on top of B |
| Method | As EXP-B |
| Actual measured result | Image encodes 2,518 → 1,962; encode time 4.43 s → 3.49 s; 828 tests OK. Wall time 566.4 s → 546.6 s, a difference that is machine noise (hashing time for identical work moved 201.0 s → 191.1 s in the same two runs) |
| Percentage improvement | 0.9 s of encode time (≈0.1 % of the subset) |
| Tests affected | sitemcp tests that upload photographs |
| Failures introduced | 0 |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Low |
| Regression risk | Low |
| Confidence level | High that the saving in sitemcp is negligible |
| Recommended next action | Hypothesis rejected for sitemcp. The suite's image cost is rendition generation in core.tests (67.6 s of 86.5 s, 05 §5.3); R-05 is re-aimed there and remains UNVERIFIED |

### EXP-E — In-memory test media storage

| Field | Record |
|---|---|
| Evidence class | Measured: no improvement; rejected |
| Hypothesis | Replacing FileSystemStorage by InMemoryStorage for tests removes disk I/O cost. |
| Baseline | P2_reverse (same wave, same instrumentation): 1950.9 s; storage saves cost 1.8 s in total |
| Controlled variable | STORAGES['default'] = InMemoryStorage in tools/audit_settings.py (AUDIT_MEM_MEDIA=1) |
| Method | Full suite, instrumented, concurrent with P2_reverse |
| Actual measured result | 1955.8 s; 2,090 tests, FAILED (failures=18, errors=4): 22 tests in core.test_brand_video (18) and core.tests (4) fail because they serve or open media by filesystem path (video range requests, EXIF, focal-point crops) |
| Percentage improvement | +0.3 % (within run-to-run noise) |
| Tests affected | 840 tests write to storage |
| Failures introduced | 22 (caused by the experiment, not by the suite) |
| Coverage implications | Would reduce coverage of file-serving code if adopted |
| Security implications | The video-delivery and private-media tests need real files |
| Implementation complexity | Low |
| Regression risk | High (breaks 22 tests for no gain) |
| Confidence level | High |
| Recommended next action | Do not pursue. Storage saves cost 1.9 s per run — disk I/O is not a bottleneck (FND-02). Keep on-disk storage; isolate and clean the directory instead (R-09) |

### EXP-F — Reduced unnecessary database access

| Field | Record |
|---|---|
| Evidence class | Unverified opportunity (analysis only) |
| Hypothesis | A material share of SQL is issued by fixtures rather than by behaviour under test. |
| Baseline | P1: 614,356 statements, 521.1 s |
| Controlled variable | None (no experiment changes queries in isolation) |
| Method | Attribution of statements to phases; EXP-B gives one measured data point |
| Actual measured result | 55 % of statements are issued in setUp/setUpTestData (339,836); EXP-B removed 8,489 statements (−3.4 %) in sitemcp. No pathological query found (FND-14); top shape is Wagtail's page-tree SELECT (50,030 executions, 54.8 s) |
| Percentage improvement | Not measured as time |
| Tests affected | All database tests |
| Failures introduced | — |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Medium |
| Regression risk | Low |
| Confidence level | Low |
| Recommended next action | Do not optimise queries directly; fixture work (R-03, R-04, R-06) reduces statements as a side effect. Track statements per test as a budget (R-20) |

### EXP-G — More appropriate TestCase selection

| Field | Record |
|---|---|
| Evidence class | Theoretical improvement |
| Hypothesis | Tests that never touch the database can run as SimpleTestCase. |
| Baseline | 116 TestCase tests issue only the 5 savepoint statements of the framework (19.3 s); 12 whole classes (52 tests, 15.7 s) issue no SQL of their own and have no class fixture |
| Controlled variable | None (would require editing test files) |
| Method | Per-test SQL counts from P1 |
| Actual measured result | Upper bound 15.7 s if the 12 classes were converted (0.8 % of the run); most of that time is the tests' own work, not the savepoints |
| Percentage improvement | ≤ 0.8 % (theoretical ceiling) |
| Tests affected | 52 |
| Failures introduced | — |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Low |
| Regression risk | Low |
| Confidence level | Medium |
| Recommended next action | Adopt as a convention for new tests (R-14, R-25); not worth a dedicated change |

### EXP-H — TransactionTestCase optimization

| Field | Record |
|---|---|
| Evidence class | Unverified opportunity (analysis only) |
| Hypothesis | TransactionTestCase cost can be cut without weakening what the tests prove. |
| Baseline | 119 tests, 563.3 s (33.0 % of per-test time); TRUNCATE flush 15.4 s; migration classes 301.9 s |
| Controlled variable | None |
| Method | Phase attribution; comparison of the same tests under EXP-A |
| Actual measured result | Under the fast hasher the 119 tests still cost 546.6 s: their cost is migrating populated schemas and rebuilding the site after each flush, not hashing. The flush itself is 2.7 % of their time |
| Percentage improvement | None demonstrated |
| Tests affected | 119 |
| Failures introduced | — |
| Coverage implications | Any conversion risks losing lock/commit semantics |
| Security implications | High if converted wrongly |
| Implementation complexity | High |
| Regression risk | High |
| Confidence level | Medium that there is no safe quick win |
| Recommended next action | Keep as they are; isolate in their own worker/shard (R-08); make the post-flush rebuild cheaper via R-06; review per class (R-07) |

### EXP-I — Parallel test execution

| Field | Record |
|---|---|
| Evidence class | Measured improvement (audit container); extrapolated for GitHub runners |
| Hypothesis | The suite is CPU-bound in one process, so Django's --parallel should scale close to the core count if isolation holds. |
| Baseline | Mean of three unchanged serial runs: 1958.0 s |
| Controlled variable | --parallel N; tblib made importable from an isolated directory |
| Method | Full suite, uninstrumented, machine otherwise idle |
| Actual measured result | without tblib: aborted after 92 s with the pickle error; `--parallel 2`: 899.6 s (2.18×), FAILED (failures=1); `--parallel 4`: 518.5 s (3.78×), FAILED (failures=1); `--parallel auto`: 504.9 s (3.88×), FAILED (failures=1). The single failure in each completed run is the order-dependent test of FND-18 |
| Percentage improvement | -73.5 % at 4 workers |
| Tests affected | 2,090 |
| Failures introduced | 1 pre-existing order dependency exposed (FND-18); 0 caused by concurrency between workers |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Medium (workflow flag, tblib, R-26, R-09) |
| Regression risk | Medium (RSK-06, RSK-10) |
| Confidence level | High here; Medium for CI (L-16) |
| Recommended next action | R-26 then R-10 (Phase 3) |

### EXP-J — Test sharding

| Field | Record |
|---|---|
| Evidence class | Extrapolated improvement (model on measured class totals) |
| Hypothesis | Independent jobs each running a balanced subset bound the wall time by the longest shard. |
| Baseline | P1 class totals, 2023.0 s of test work |
| Controlled variable | Number of shards (classes packed longest-first) |
| Method | tools/shard_model.py; +16.3 s per shard for database creation (measured); job start-up on CI adds ≈50 s per job (06) |
| Actual measured result | Unchanged suite: 4 shards → longest 522.4 s; 6 → 353.7 s; 8 → 269.7 s. With the fast hasher: 4 shards → 379.1 s. Floor: the largest single class is 177.0–202.0 s |
| Percentage improvement | -74.2 % at 4 shards (extrapolated) |
| Tests affected | 2,090 |
| Failures introduced | Not run |
| Coverage implications | Risk of a module being in no shard: needs a count reconciliation job |
| Security implications | None |
| Implementation complexity | Medium (matrix, label lists, reconciliation) |
| Regression risk | Medium |
| Confidence level | Medium |
| Recommended next action | R-11 after Phase 3, only if --parallel in one job does not meet the target |

### EXP-K — Dependency caching

| Field | Record |
|---|---|
| Evidence class | Measured (CI history): already effective |
| Hypothesis | pip installation is a material part of the job. |
| Baseline | 60 CI runs with parsed logs |
| Controlled variable | None |
| Method | Step timings from job logs (tools/ci_collect.py) |
| Actual measured result | pip cache hit in 60 of 60 runs; `pip install` 8–14 s; whole job overhead outside the test command 47–59 s; test step = 91.7 % of workflow time |
| Percentage improvement | ≤ 10 s available (≈0.5 %) |
| Tests affected | — |
| Failures introduced | — |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | — |
| Regression risk | — |
| Confidence level | High |
| Recommended next action | No action (FND-25) |

### EXP-L — Local database reuse with --keepdb

| Field | Record |
|---|---|
| Evidence class | Measured: small saving, and unsafe with this suite |
| Hypothesis | --keepdb removes the 14–16 s of database creation and migration from repeated local runs. |
| Baseline | `manage.py test --keepdb catalog`, first run (creates and keeps the database): setup 13.852 s; 30 tests, OK |
| Controlled variable | Second identical run reusing the kept database |
| Method | Two consecutive runs on a dedicated database |
| Actual measured result | Second run: setup 0.474 s, then FAILED (errors=4): every class that seeds the site failed in setUpClass |
| Percentage improvement | −13.4 s of database setup per run (13.852 s → 0.474 s), a fixed amount whatever the label |
| Tests affected | Any local run |
| Failures introduced | 4 class-level errors in the second run: `AttributeError: 'NoneType' object has no attribute 'id'` in `seed_site` — Wagtail's root collection, created by a migration, was removed by the TRUNCATE flush of `MigrationKeepsContentTests` (a TransactionTestCase) at the end of the first run |
| Coverage implications | None |
| Security implications | None |
| Implementation complexity | Low |
| Regression risk | Medium: a kept database flushed by a TransactionTestCase no longer holds migration-created rows |
| Confidence level | High |
| Recommended next action | Do not recommend --keepdb for this suite as it stands (FND-35). It is only safe for labels with no TransactionTestCase and after a run that had none. Document in CLAUDE.md conventions (R-25); CI must keep creating a fresh database |

### EXP-M — Test pyramid restructuring

| Field | Record |
|---|---|
| Evidence class | Theoretical improvement |
| Hypothesis | Moving logic tests from integration level to unit level reduces cost. |
| Baseline | Integration 1,173 tests / 1,377.6 s; Component 817 / 266.5 s; Unit 23 / 0.02 s |
| Controlled variable | None |
| Method | Cost per level from P1 |
| Actual measured result | An integration test costs 1.17 s on average, a component test 0.33 s — but 0.5–0.7 s of the former is per-test fixture hashing that R-01/R-03 remove for every level. After fixtures are fixed the remaining difference is the request cycle itself, which is what those tests exist to exercise |
| Percentage improvement | Not quantifiable without rewriting tests |
| Tests affected | — |
| Failures introduced | — |
| Coverage implications | Rewriting risks losing middleware/permission coverage |
| Security implications | Medium |
| Implementation complexity | High |
| Regression risk | High |
| Confidence level | Low |
| Recommended next action | Not recommended as a programme. New pure-logic tests should start at unit level (R-14, R-25) |

### EXP-N — Dedicated self-hosted runner architecture

| Field | Record |
|---|---|
| Evidence class | Unverified opportunity (not performed) |
| Hypothesis | A dedicated runner removes the 1.05×–1.43× variation and may be faster per core. |
| Baseline | GitHub-hosted runs of the same 2,090 tests: 1,239–1,899 s |
| Controlled variable | — |
| Method | Not performed: requires external infrastructure, which this audit may not create |
| Actual measured result | No measurement. The audit container (a dedicated 4-core VM) ran the suite in 1,958 s — slower than five of six hosted runs — which shows that 'dedicated' is not automatically 'faster' |
| Percentage improvement | Unknown |
| Tests affected | — |
| Failures introduced | — |
| Coverage implications | None |
| Security implications | High: public repository, pull-request code would run on owned infrastructure; must never share a host with production (RSK-12) |
| Implementation complexity | High |
| Regression risk | High |
| Confidence level | Low |
| Recommended next action | Not recommended (R-22) |

### EXP-A+B+D — Cumulative: fast hasher + shared accounts + memoised image bytes (sitemcp)

| Field | Record |
|---|---|
| Evidence class | Measured (subset) |
| Hypothesis | Once hashing is cheap, moving accounts to setUpTestData saves only their SQL. |
| Baseline | X_solo_base: unchanged copy, sitemcp, 770.6 s; X_fast_base: same with fast hasher, 352.8 s |
| Controlled variable | B and D applied in the copy, on top of the fast hasher |
| Method | Three consecutive runs with one other single-process job on the 4-core machine |
| Actual measured result | A alone: 770.6 s → 352.8 s (-54.2 %). A+B+D: 346.7 s (-55.0 % vs unchanged; -1.7 % vs A alone). SQL statements 247,209 → 238,644 |
| Percentage improvement | -55.0 % cumulative; B+D add -1.7 % beyond A |
| Tests affected | 828 |
| Failures introduced | 0 |
| Coverage implications | None |
| Security implications | As A and B |
| Implementation complexity | — |
| Regression risk | — |
| Confidence level | High |
| Recommended next action | Confirms the savings of A and B overlap: do A first; B (R-03) is then worth doing for its SQL and for robustness, not for a second 28 % |

### EXP-A+I — Cumulative: fast hasher + --parallel 4 (full suite)

| Field | Record |
|---|---|
| Evidence class | Measured improvement (audit container) |
| Hypothesis | The two largest levers are independent and multiply. |
| Baseline | Serial mean 1958.0 s |
| Controlled variable | AUDIT_FAST_HASH=1 and --parallel 4 with tblib |
| Method | Full suite, uninstrumented, machine otherwise idle |
| Actual measured result | 392.9 s; 2090 tests; FAILED (failures=1) (failure: test_every_weekday_is_offered_saturday_first) |
| Percentage improvement | -79.9 % (5.0× faster) |
| Tests affected | 2,090 |
| Failures introduced | 1 — the order-dependent test of FND-18, not caused by either change |
| Coverage implications | None |
| Security implications | As A |
| Implementation complexity | As R-01 + R-10 |
| Regression risk | As R-01 + R-10 |
| Confidence level | High here; Medium for CI |
| Recommended next action | This is the measured basis for the 10-minute target (12 §12.6) |

### EXP-OVH — Instrumentation overhead (supplementary)

| Field | Record |
|---|---|
| Evidence class | Measured |
| Hypothesis | audit_runner.py adds a small, bounded overhead. |
| Baseline | `sitemcp.tests.test_oauth core.test_indexing` (84 tests), plain runner: mean 64.2 s over 3 runs |
| Controlled variable | --testrunner=audit_runner.AuditRunner |
| Method | Three alternating pairs, machine otherwise idle |
| Actual measured result | Instrumented mean 64.21 s; pairs: 63.2/64.2, 65.7/64.1, 63.7/64.4 |
| Percentage improvement | +0.0 % overhead |
| Tests affected | 84 |
| Failures introduced | 0 |
| Coverage implications | — |
| Security implications | — |
| Implementation complexity | — |
| Regression risk | — |
| Confidence level | Medium (small sample) |
| Recommended next action | Phase shares in 05 are computed inside instrumented runs and are unaffected; absolute seconds there carry this overhead |

## 11.5 Conclusions

1. **One change dominates: the fast hasher (EXP-A).** Measured −28.4 % on the complete suite with no failure
   and no test edited.
2. **Parallel execution works (EXP-I)** once `tblib` is present, and exposes exactly one pre-existing
   order-dependent test; the measured speed-up at 4 workers is close to linear.
3. **A and I multiply (EXP-A+I)**: the complete suite in about six and a half minutes on the audit machine.
4. **Fixture sharing (EXP-B/C) is real but overlaps A.** After A it is worth doing for the SQL it removes and
   for parallel robustness, not for another 28 %.
5. **Three popular ideas do not pay here:** in-memory media storage (EXP-E: no gain, 22 failures), memoised
   image bytes in `sitemcp` (EXP-D: ≈1 s), `--keepdb` (EXP-L: 14 s, and unsafe with this suite).
6. **Dependency caching (EXP-K) is already done.** A self-hosted runner (EXP-N) is not supported by any
   measurement.
