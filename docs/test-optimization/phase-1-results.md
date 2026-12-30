# Test performance — Phase 1 results

Phase 1 implements five recommendations of the Phase 0 audit (`docs/test-audit/`, merged in
[omarqatu/opal-galaxy-web#73](https://github.com/omarqatu/opal-galaxy-web/pull/73)): R-01 and R-02 (fast password
hashing in tests, with a guard on production), R-26 (language isolation), R-10 (parallel execution) and R-19 with R-16
(record the runner, keep the whole suite as the gate). The Phase 0 documents are a historical record and are not
edited; every number below is new, measured for this phase, and labelled with where it was measured.

| | |
|---|---|
| Base commit | `b86e5bc` (`main` after the audit was merged) |
| Last code commit, measured three times on GitHub Actions | `b2eabc25b95328f77f5aa770512359d1ffa5bf02` (the commit after it adds this document, `status.md` and the roadmap entry: no code) |
| Pull request | [omarqatu/opal-galaxy-web#75](https://github.com/omarqatu/opal-galaxy-web/pull/75) |
| Database | PostgreSQL 17.12 (`postgres:17-alpine`) in the session and in CI |
| Raw data | `data/phase-1-local-runs.csv`, `data/phase-1-ci-runs.csv`, `data/phase-1-class-durations.csv` |

## 1. Result

| Configuration | Where | Tests | Test duration | Against the original |
|---|---|---|---|---|
| Original: serial, production hashing (Phase 0 mean of three) | session container | 2,090 | 1958 s (32 min 38 s) | — |
| Original, measured again for this phase on `main` | session container | 2090 | 2005 s (33 min 25 s) | — |
| Fast hashing only (serial) | session container | 2116 | 1400 s (23 min 20 s) | -30.2 % |
| Parallel only (4 workers, production hashing) | session container | 2116 | 523 s (8 min 43 s) | -73.9 % |
| **Both: fast hashing + 4 workers** (mean of five runs, 407–489 s) | session container | 2116 | **442 s (7 min 22 s)** | **-78.0 %** (4.54×) |
| Original on GitHub Actions (run #165, the Phase 0 reference) | GitHub-hosted runner | 2,090 | 1,944 s (32 min 24 s) | — |
| **Both, on GitHub Actions** (three consecutive runs of one commit) | GitHub-hosted runner | 2116 | **393–497 s (mean 7 min 40 s)** | **-76.3 %** (4.22×) |

The test count rose from 2,090 to 2116: 26 tests were added and none was removed, renamed, skipped or
weakened (the two sets of test IDs were compared: 0 removed, 26 added). The complete suite still runs on every pull
request and before every build.

**Against the target.** The target was 6–10 minutes for the full test execution, with a stretch goal below 6.
In the session container the suite runs in about 7.4 minutes. On GitHub Actions three consecutive runs of the
same commit took 6 min 33 s, 8 min 17 s, 8 min 11 s for the tests and 7 min 21 s, 9 min 10 s, 9 min 03 s for the
whole job. **The target is met**: every GitHub run is inside 6–10 minutes for the tests, and the fastest is at the edge of the stretch goal (6 min 33 s). The stretch goal of staying below 6 minutes is not met and, with the largest single class at about 2.8 minutes in one worker and GitHub's runners at 2 physical cores, is not reachable by configuration alone (sections 9 and 10).

## 2. What changed

### 2.1 Fast password hashing, for tests only (R-01, R-02)

- `opal/test_settings.py` is `opal.settings` plus one line: `PASSWORD_HASHERS` holds Django's `MD5PasswordHasher`.
- `manage.py` selects that module **only when the command is `test`**. `opal/wsgi.py`, `entrypoint.sh`, the
  `Dockerfile` and every other management command still load `opal.settings`, which does not mention a hasher at
  all and therefore runs on Django's default: PBKDF2-SHA256 at 1,000,000 iterations.
- The module refuses to load outside a test run (`ImproperlyConfigured` unless `test` is on the command line), so
  pointing `DJANGO_SETTINGS_MODULE` at it in a deployment stops the process at start-up instead of weakening it.
- `core/test_password_hashing.py` (8 tests) is the guard:

| Test | What it proves |
|---|---|
| `test_production_settings_hash_with_pbkdf2_at_full_strength` | `opal.settings`, loaded in a fresh process with `DEBUG` off, hashes with `pbkdf2_sha256` at Django's full iteration count (≥ 1,000,000), and the fast hasher is not in its list |
| `test_production_settings_do_not_name_a_hasher_at_all` | `opal/settings.py` contains no `PASSWORD_HASHERS` line where a weaker hasher could be added unnoticed |
| `test_the_test_settings_refuse_to_load_outside_a_test_run` | a process that is not a test run cannot import `opal.test_settings` |
| `test_manage_py_uses_the_production_settings_for_every_other_command` | `manage.py shell` resolves to `opal.settings` and PBKDF2 |
| `test_nothing_a_deployment_runs_names_the_test_settings` | `wsgi.py`, `entrypoint.sh`, `Dockerfile`, `settings.py`, `urls.py` do not name the module; `manage.py` names it in one conditional |
| `test_the_test_run_itself_uses_the_test_settings_and_the_fast_hasher` | the run is on the settings it is meant to be on |
| `test_an_account_created_with_the_production_hasher_is_stored_as_pbkdf2_and_can_sign_in` | real PBKDF2 hashing still works end to end (create, authenticate, reject a wrong password) |
| `test_a_fast_hash_is_not_accepted_by_the_production_hashers` | a hash made by the test hasher does not verify under the production hashers |

No existing test depended on the stored hash format: all 2,090 pass unchanged with the fast hasher. Application code
that hashes through Django's password API (`sitemcp/models.py` hashes upload tokens with `make_password`) follows the
setting, so it is fast in tests and PBKDF2 in production, as before.

### 2.2 Language isolation (R-26)

**Cause, measured for this phase.** `LocaleMiddleware` activates the request's language for the thread and nothing
deactivates it. A probe run over the 2,090 original tests found that **1,256 tests in
206 classes end with a language still active** (67 of them with Arabic), and that
4 tests start with a language left by their own class fixture. Which language a test inherited
depended on execution order and, under `--parallel`, on which worker it landed on. One test read a lazily translated
label without naming a language: `core.test_contact_hours.WorkingHoursValidationTests
.test_every_weekday_is_offered_saturday_first` (`'السبت' != 'Saturday'`).

**Fix, in two places.**

1. *The test itself.* It now reads the weekday label inside `translation.override("en")` and asserts `Saturday`,
   and inside `translation.override("ar")` and asserts `السبت`. The English assertion is unchanged and an Arabic one
   is added.
2. *Every test.* With 1,256 tests leaving a language behind, editing them one by one would have been a
   large change that the next new test would undo. `opal/test_runner.py` instead deactivates the language in
   `startTest`, the hook the result object receives before every test and after the class fixtures. It does this in
   both result classes Django uses (serial, and the one inside each `--parallel` worker). Nothing is caught, retried
   or reordered; a test that fails still fails (`test_the_reset_does_not_hide_a_failing_test`).

`core/test_language_isolation.py` (9 tests) reproduces the confirmed order (an Arabic request, then the weekday
test with no reset in between), asserts the mechanism itself (a request leaves its language active), and covers both
result classes.

### 2.3 Parallel execution (R-10)

- `requirements-test.txt` = `requirements.txt` + `tblib==3.2.2` (released 12 November 2025). CI and development
  sessions install it; the Docker image installs `requirements.txt` only, and a test asserts that.
- Isolation between worker processes:

| Resource | How it is isolated | Evidence |
|---|---|---|
| Database | Django clones the test database once per worker (`test_opal_1` … `test_opal_4`) | run logs: four `Cloning test database` lines; migration and `TransactionTestCase` classes pass in every parallel run |
| Files | New: each worker writes under `DATA_DIR/test-worker-<n>` and `MEDIA_ROOT/test-worker-<n>` (`opal/test_runner.py`). Before, all workers shared one tree | after every parallel run the data directory holds only `test-worker-1…4` trees (11998 files in run `PAR4`), nothing at the shared level |
| Cache | Django's default `LocMemCache`: one cache per process | asserted in `core/test_parallel_isolation.py` |
| Language | reset before every test (2.2) | parallel runs in normal, reversed and shuffled order |

- `.github/workflows/deploy.yml`, **test job only**: installs `requirements-test.txt`, prints the runner's hardware,
  and runs `python manage.py test --noinput --parallel auto --timing`. The `build` and `deploy` jobs, the triggers,
  the permissions and the secrets are byte-for-byte unchanged, and both still `need` the test job.

**Failures found while enabling it, and how they were resolved.** Both were in the new Phase 1 code, both were
reported properly because `tblib` is installed, and neither was hidden:

| Seen in | Failure | Root cause | Resolution |
|---|---|---|---|
| first `--parallel 4` run | `test_the_test_run_itself_uses_the_test_settings…`: `None != 'opal.test_settings'` | the first version switched worker directories with a permanently enabled `override_settings`, which wraps the settings object and hides its module name | the two settings are now changed in place and announced with `setting_changed`; a test asserts the settings object is not wrapped |
| `--parallel 4 --reverse` and `--shuffle` | `test_a_request_for_an_arabic_page…`: `the connection is closed` | the new regression test ran the weekday test as a nested suite; tearing the nested class down closed the running class's database connection, which only mattered in an order that put a database test after it | the weekday test's body is called directly; reversed and shuffled runs repeated and green |

### 2.4 Do the new guard tests bite?

Each of these deliberate regressions was applied to a disposable copy of the final code and the new test modules
were run against it. Every one is caught.

| Deliberate regression | Tests that fail |
|---|---|
| `PASSWORD_HASHERS = [MD5…]` added to `opal/settings.py` | 3 (`…hash_with_pbkdf2_at_full_strength`, `…do_not_name_a_hasher_at_all`, `…manage_py_uses_the_production_settings…`) |
| The "test run only" check removed from `opal/test_settings.py` | 1 (`…refuse_to_load_outside_a_test_run`) |
| `opal/wsgi.py` pointed at `opal.test_settings` | 1 (`…nothing_a_deployment_runs_names_the_test_settings`) |
| `manage.py` made to select the test settings for every command | 2 |
| The language reset removed from the runner | 4 |
| The weekday test put back to reading the label without a language | 1 (`…passes_straight_after_an_arabic_request`) |
| `tblib` added to `requirements.txt` (the image's requirements) | 1 |

### 2.5 Runner record and the gate (R-19, R-16)

The test job prints CPU model, logical CPUs, topology, CPU quota, memory, runner image and Python version before the
tests: hardware and image facts only, no environment dump. The suite remains the mandatory gate: nothing is
selected, sharded, skipped or retried, and `build` still depends on `test`.

## 3. Measurements in the session container

Machine: 4 CPUs (Intel Xeon 2.10 GHz, one thread per core), 15.7 GiB memory, Python 3.13.18, PostgreSQL 17.12 in Docker. Every run starts from an empty data directory and a freshly created database, and ran
alone on the machine unless stated. "Test duration" is the runner's own `Ran N tests in …` line; database creation
(≈16 s, once) is outside it.

| Run | Command | Tests | Seconds | | Result | Python CPU / wall | Note |
|---|---|---|---|---|---|---|---|
| `SEQ_main` | `manage.py test --noinput --timing` | 2090 | 2004.7 | 33 min 25 s | FAILED (errors=1) | 0.74 | unchanged `main` (`b86e5bc`): the original. The one error is a pre-existing intermittent failure, see 3.4; all 2,090 tests ran, so the duration stands |
| `SEQ_fast` | `manage.py test --noinput --timing` | 2116 | 1400.1 | 23 min 20 s | OK | 0.66 | fast hashing, one process |
| `PAR4_pbkdf2` | `manage.py test --noinput --timing --parallel 4 --settings=p1_pbkdf2` | 2116 | 523.0 | 8 min 43 s | FAILED (failures=2) | 2.70 | 4 workers with production hashing (measurement-only settings module); the two failures are the two tests that assert the run is on `opal.test_settings`, which this measurement deliberately is not |
| `PAR2` | `manage.py test --noinput --timing --parallel 2` | 2116 | 659.0 | 10 min 59 s | OK | 1.38 |  |
| `PAR4` | `manage.py test --noinput --timing --parallel 4` | 2116 | 435.1 | 7 min 15 s | OK | 2.12 |  |
| `PAR4_b` | `manage.py test --noinput --timing --parallel 4` | 2116 | 467.5 | 7 min 47 s | OK | 2.12 | repeat |
| `PAR4_c` | `manage.py test --noinput --timing --parallel 4` | 2116 | 488.7 | 8 min 09 s | OK | 2.09 | repeat |
| `PARauto` | `manage.py test --noinput --timing --parallel auto` | 2116 | 410.6 | 6 min 51 s | OK | 2.16 | `auto` = 4 on this machine |
| `PAR4_reverse2` | `manage.py test --noinput --timing --parallel 4 --reverse` | 2116 | 497.2 | 8 min 17 s | OK | 1.83 | reversed order |
| `PAR4_shuffle2` | `manage.py test --noinput --timing --parallel 4 --shuffle 20261230` | 2116 | 464.1 | 7 min 44 s | OK | 2.04 | shuffled, seed 20261230 |
| `SEQ_shuffle` | `manage.py test --noinput --timing --shuffle 20261230` | 2116 | 1453.8 | 24 min 14 s | OK | 0.68 | serial, shuffled, seed 20261230; ran side by side with another serial run, so its duration is not a benchmark |
| `SEQ_reverse` | `manage.py test --noinput --timing --reverse` | 2116 | 1445.3 | 24 min 05 s | FAILED (failures=1) | 0.68 | serial, reversed, first attempt (side by side with the previous row): one pre-existing test failed on an undefined row order, see 3.5 |
| `SEQ_reverse2` | `manage.py test --noinput --timing --reverse` | 2116 | 1383.3 | 23 min 03 s | OK | 0.67 | serial, reversed, after that test was fixed; ran alone |
| `PAR4_durations` | `manage.py test --noinput --timing --parallel 4 --durations 0` | 2116 | 407.2 | 6 min 47 s | OK | 2.14 | with `--durations 0`, used for section 9 |

### 3.1 Independent and cumulative effect

| Change | Measured | Effect |
|---|---|---|
| Fast hashing alone | 2005 s → 1400 s | -30.2 % (605 s) |
| 4 workers alone | 2005 s → 523 s | -73.9 % (3.83×) |
| Both together (mean of five) | 2005 s → 442 s | -78.0 % (4.54×) |
| 4 workers, given fast hashing | 1400 s → 442 s | 3.17× on 4 cores |
| Fast hashing, given 4 workers | 523 s → 442 s | -15.5 % |

The two effects multiply rather than add; the "both" row is measured, not derived. The language fix (R-26) has no
effect on duration; it is what makes the parallel run pass.

### 3.2 Choosing the worker count

| Workers | Seconds | Speed-up over serial fast hashing | Efficiency per worker |
|---|---|---|---|
| 1 | 1400 | 1.00× | 100 % |
| 2 | 659 | 2.12× | 106 % |
| 4 (three runs with `--parallel 4`, one with `auto`, one with `--durations`) | 407–489, mean 442 | 3.17× | 79 % |

CPU resources were checked before choosing: `nproc` reports 4, `lscpu` one thread per core, and the cgroup CPU quota is −1 (no limit), so four workers have four real cores. `--parallel 4` and `--parallel auto` are the same
configuration on a 4-CPU machine (`auto`: 411 s, inside the range of the `4` runs).

**Noise.** Five runs of that one configuration took 407–489 s
(±9 % around the mean). The sampler shows why: the Python CPU time for the
identical work varied between 899 s and 1,035 s from run to run, so the virtual machine itself was faster at some
moments than at others. Rows measured once (2 workers, and 4 workers with production hashing) carry that uncertainty,
which is also why 2 workers appear slightly better than twice as fast. **`--parallel auto` is the
configuration enabled in CI**: it is as fast as 4 on today's 4-CPU runners, all runs with it were stable, and it
follows the runner if GitHub changes the CPU count, where a fixed 4 would oversubscribe a smaller runner or waste a
larger one.

### 3.3 Order independence

| Order | Serial | `--parallel 4` |
|---|---|---|
| Normal | OK (2116 tests) | OK, five times |
| Reversed | OK (after the fix in 3.5) | OK |
| Shuffled (seed 20261230) | OK | OK |

### 3.4 A pre-existing intermittent failure, found by the baseline run (not fixed here)

The baseline run on **unchanged `main`** ended with one error:

```
ERROR: test_constant_in_the_number_of_sources
       (sitecontent.tests.test_expansion_hardening.EvidenceAccessQueryCountTests)
psycopg.errors.UniqueViolation: duplicate key value violates unique constraint
       "sitecontent_technicalsource_reference_key"
DETAIL: Key (reference)=(SRC-20261230-E7D4) already exists.
```

- **Cause.** `sitecontent/models.py::_reference` builds `SRC-<date>-<4 hex digits>`: 65,536 possible values per
  day, on a column with a unique constraint, with no retry. This test records 33 sources in one transaction, so
  two of them collide with probability 0.8 % each time it runs (the birthday bound for 33 draws from 65,536).
  Other tests record fewer sources and add a little to that.
- **It is not caused by this phase**: it happened on `main`, serially, with production hashing. It did not occur
  in any of the Phase 1 runs listed above, nor in the eight complete runs of Phase 0, which is consistent with a
  probability of about 1 % per run. Phase 0 reported "no flaky test" from those eight runs; this is new evidence.
- **It is also a small production defect**, not only a test problem: two sources (or two content batches, which use
  the same function) recorded on the same day collide with probability 1 in 65,536 per pair, and the person would
  see an error instead of a saved record.
- **Not fixed in this pull request**, deliberately: the fix is in application code (retry on collision, or a longer
  suffix), and this phase must not change application logic. It is a separate, small pull request. Until then
  roughly one CI run in a hundred can fail on this test; re-running that job is the honest response, and the
  failure message above identifies it.

### 3.5 A pre-existing undefined row order, found by the reversed serial run (fixed in the test)

`sitecontent.tests.test_expansion.PublicationTests.test_bulk_mixed_publication` listed the `KnowItem` rows before
and after a publication and compared the two lists. The fixture's two items have no `sort_order`, so the model's
ordering (`sort_order` only) leaves their relative order to PostgreSQL, and in one reversed serial run they came
back swapped: `[(5229, …), (5228, …)] != [(5228, …), (5229, …)]`, same rows, same content. Both reads now add
`.order_by("pk")`. What the test asserts is unchanged (the same rows, ids, titles and text survive the publication);
only the order in which the two lists are read is now defined. The reversed serial run was repeated and passed.

This is the only existing test whose body was changed besides the weekday test of R-26.

## 4. GitHub Actions

### 4.1 The runner (recorded by the new step)

| Run | CPU model | Logical CPUs | Topology | CPU quota | Memory | Image, Python | Test duration |
|---|---|---|---|---|---|---|---|
| 52737006690 / 1 (`33e5034`) | AMD EPYC 7763 64-Core Processor | 4 | not recorded yet | none | 15.6 GiB | ubuntu26 20261214.36.1, 3.12.16 | 579 s |
| 52756206485 / 1 (`b2eabc2`) | AMD EPYC 9V45 96-Core Processor | 4 | 2 cores × 2 threads | none | 15.6 GiB | ubuntu26 20261214.36.1, 3.12.16 | 393 s |
| 52756206485 / 2 (`b2eabc2`) | INTEL(R) XEON(R) PLATINUM 8573C | 4 | 2 cores × 2 threads | none | 15.6 GiB | ubuntu26 20261214.36.1, 3.12.16 | 497 s |
| 52756206485 / 3 (`b2eabc2`) | AMD EPYC 9V45 96-Core Processor | 4 | 2 cores × 2 threads | none | 15.6 GiB | ubuntu26 20261214.36.1, 3.12.16 | 491 s |

GitHub assigned three different CPU models to four runs of this pull request, all with 4 logical CPUs that are **2 physical cores with 2 threads each**, 15.6 GiB of memory and no CPU quota. The session container has 4 real cores, which is why it scales better with four workers. The CPU model is not the whole story either: two runs on the same model (EPYC 9V45) took 393 s and 491 s, so the host's load matters too. This is the variation Phase 0 could only infer (FND-20: identical commits 1.05×–1.43× apart); it is now recorded in every run.

### 4.2 Three consecutive runs of the same commit (`b2eabc2`)

| # | Run | Result | Tests | Test duration | Test step | Whole job | build / deploy |
|---|---|---|---|---|---|---|---|
| 1 | [run 52756206485, attempt 1](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52756206485/attempts/1) | success | 2116 (OK) | 392.9 s (6 min 33 s) | 6 min 49 s | 7 min 21 s | build skipped, deploy skipped |
| 2 | [run 52756206485, attempt 2](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52756206485/attempts/2) | success | 2116 (OK) | 497.0 s (8 min 17 s) | 8 min 35 s | 9 min 10 s | build skipped, deploy skipped |
| 3 | [run 52756206485, attempt 3](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52756206485/attempts/3) | success | 2116 (OK) | 491.0 s (8 min 11 s) | 8 min 30 s | 9 min 03 s | build skipped, deploy skipped |

All three are attempts of one workflow run of the `pull_request` event on the same commit, started one after the other with GitHub's *re-run* (attempt 1 is the push itself). None was a retry of a failure: there was no failure. `build` and `deploy` were skipped in each, as on every pull request, so nothing was built or deployed. 0 tests were skipped.

Earlier runs of this pull request (earlier commits of the same branch), for completeness:

| Run | Commit | Result | Tests | Test duration | Whole job |
|---|---|---|---|---|---|
| [run 52737006690, attempt 1](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52737006690/attempts/1) | `33e5034` | success | 2116 | 578.9 s | 10 min 34 s |

### 4.3 Against the Phase 0 baseline

| | Phase 0 | Phase 1 (three runs of `b2eabc2`, mean) | Change |
|---|---|---|---|
| Tests | 2,090 | 2116 | +26 |
| Test duration, run #165 (the reference) | 1,944.1 s | 460.3 s | -76.3 % (4.22×) |
| Test duration, range of the Phase 0 history for the same tests | 1,239–1,899 s | 393–497 s | |
| Same day, another pull request on the old configuration (run #166) | 1,796.1 s | 460.3 s | -74.4 % |
| Whole test job | 21–32 min | 8 min 31 s (7 min 21 s–9 min 10 s) | |
| All four Phase 1 runs so far, slowest CPU included | | 393–579 s (6.5–9.7 min) | |
| Session container, same configuration | 1958 s | 442 s | -77.4 % |

## 5. Acceptance criteria

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | All existing tests remain present and passing | Met | test IDs on `main` and on the branch compared: 0 removed, 26 added; every run of the branch reports 2116 tests. Two existing tests were edited, neither weakened (2.2 and 3.5) |
| 2 | New regression tests pass | Met | 26 new tests in three modules, in every run |
| 3 | Sequential execution passes | Met | `SEQ_fast`, `SEQ_reverse2`, `SEQ_shuffle` |
| 4 | Parallel execution passes | Met | 2, 4 and auto workers; reversed; shuffled; three CI runs |
| 5 | No newly skipped tests | Met | 0 skipped in every run (no `skipped=` in any log) |
| 6 | Production password hashing unchanged | Met | `opal/settings.py` untouched; guard tests in 2.1 |
| 7 | Migration checks pass | Met | `makemigrations --check --dry-run`: `No changes detected`, in the session and in every CI run; no migration added |
| 8 | Three consecutive successful GitHub Actions runs on the final commit | Met | section 4.2 for the last code commit; the documentation-only commit on top of it was run three times as well, and those links are in the pull request description (a document cannot contain the results of the commit that adds it) |
| 9 | No build or deployment behaviour changes | Met | only the `test` job's steps differ in `deploy.yml`; `build` and `deploy` were skipped in every pull-request run, as before |
| 10 | All changes reversible | Met | section 7 |

## 6. Risk assessment

| Risk | Likelihood | Impact | Mitigation in this change |
|---|---|---|---|
| The fast hasher reaches a deployment | Very low | High | the module refuses to load outside `manage.py test`; nothing a deployment runs names it; five guard tests fail if any of that changes |
| A test passes on the fast hasher but real hashing is broken | Very low | Medium | two tests exercise the production hasher for real; hashing itself is Django's code, not the project's |
| A new test depends on what ran before it and fails only on some workers | Low | Low (a red run, never a wrong green) | language reset before every test; per-worker files; `tblib` reports the real failure; rule written into `README.md` and `CLAUDE.md` |
| The language reset hides a real defect | Very low | Medium | it changes the state a test *starts* in to that of a fresh process; in production every request activates its own language, so no production path relies on a leaked one |
| Parallel runs are less deterministic than serial ones | Low | Low | nine local and 4 CI parallel runs of the final code, all green; a serial run stays one flag away |
| GitHub changes the runner size | Medium | Low | `--parallel auto` follows the CPU count; the hardware is now printed in every run, so a slower run can be explained |
| Private API: the runner subclasses Django's parallel suite and imports `django.test.runner._init_worker` | Low | Low (tests fail loudly on upgrade) | covered by `core/test_parallel_isolation.py` and `core/test_language_isolation.py`; Django 5.2 is an LTS |
| Disk use: workers write ≈488 MB under `DATA_DIR` per run, as before | Unchanged | Low | CI runners are discarded after the job; not addressed in this phase (R-09) |

## 7. Rollback

Each part can be reverted on its own; none touches data, migrations or production behaviour.

| To undo | Do |
|---|---|
| Everything | revert the merge commit of the pull request |
| Parallel execution in CI only | in `.github/workflows/deploy.yml`, change the test command back to `python manage.py test --noinput` |
| Fast hashing only | delete the `PASSWORD_HASHERS` line in `opal/test_settings.py` (and the first test of `core/test_password_hashing.py`, which asserts it) |
| Language reset only | delete the `TEST_RUNNER` line in `opal/test_settings.py` (the weekday test stays correct by itself) |
| Per-worker directories only | delete `init_worker = init_worker` in `OpalParallelTestSuite` |
| One-off, without a commit | `python manage.py test --noinput --settings=opal.settings` runs the old configuration (the tests that assert the new one will fail, by design) |

## 8. Developer commands

```bash
pip install -r requirements-test.txt               # application requirements + tblib
export DEBUG=1 DATA_DIR=/tmp/data DATABASE_URL=postgres://opal:opal@localhost:5432/opal
python manage.py test --noinput --parallel auto    # what CI runs: the whole suite, one worker per CPU
python manage.py test --noinput                    # the whole suite in one process
python manage.py test --noinput core.test_leads    # one module
python manage.py test --noinput --parallel auto --shuffle     # order-independence check
python manage.py makemigrations --check --dry-run
```

`README.md` (new *Tests* section) and `CLAUDE.md` carry the same commands.

## 9. Remaining bottlenecks

Measured on run `PAR4_durations` (`--parallel 4 --durations 0`, 2116 tests in
407.226 s). `--durations` prints each test's own time (its `setUp`, body and
`tearDown`); class fixtures are not in it. Four workers for 407 s are
1629 worker-seconds; the tests themselves account for 1156 of them
(71 %). The rest
(472 worker-seconds) is class fixtures (`setUpTestData`, `setUpClass`), the
flush after each `TransactionTestCase`, and workers idling at the end while the last long class finishes. Full table:
`data/phase-1-class-durations.csv`.

| # | Bottleneck | Measured | Why it matters now |
|---|---|---|---|
| 1 | One class that cannot be split across workers: `core.test_contact_migrations.ContactSettingsMigrationTests` (14 tests) | 167 s in one worker = 41 % of the whole run's wall time | Django hands out whole classes. This class alone sets the floor: no number of workers can finish before it does |
| 2 | Migration tests as a group (14 classes, 54 tests) | 309 s = 27 % of test time for 2.6 % of the tests | each one migrates the schema back and forward; protected tests (data safety), to be kept |
| 3 | Classes named as concurrency, race or simultaneous-request tests (20 classes, 97 tests) | 144 s = 12 % | mostly `TransactionTestCase` with real threads: commit, flush and rebuild per test; protected, to be kept |
| 4 | Class fixtures, flushes and end-of-run idling | 472 worker-seconds (29 %) | the part that a fixture restructuring would address; see section 10 |
| 5 | Concentration | the 10 slowest classes hold 37 % of test time, the 50 slowest 72 %, of 311 classes | the long tail is flat: no single remaining change is worth another 28 % |
| 6 | The runner's CPU | the same commit took 393–497 s on GitHub depending on the machine assigned (section 4) | now the largest source of variation, and outside the repository's control |
| 7 | Database creation | 16 s here, 12–16 s on GitHub, once per run, not parallel | 3–4 % of a run |
| 8 | Parallel efficiency | 4 workers give 3.17× here; GitHub's 4 logical CPUs are 2 cores with 2 threads each | adding workers beyond the physical cores cannot help CPU-bound tests |

The ten slowest classes in that run:

| Class | Tests | Seconds |
|---|---|---|
| `core.test_contact_migrations.ContactSettingsMigrationTests` | 14 | 166.8 |
| `core.tests.FieldPhotoTests` | 20 | 37.6 |
| `sitecontent.tests.test_expansion_concurrency.ExpansionRaceTests` | 11 | 32.7 |
| `core.test_visibility.VisibilitySplitMigrationTests` | 5 | 32.1 |
| `sitecontent.tests.test_final_concurrency.SimultaneousPreparationTests` | 10 | 31.1 |
| `sitemcp.tests.test_unpublication.ListPublishedTests` | 23 | 31.0 |
| `core.tests.GalleryLayoutTests` | 14 | 26.0 |
| `core.test_albums.BoundedReadTests` | 7 | 24.5 |
| `sitecontent.tests.test_expansion_hardening_concurrency.PreparationEvidenceRaceTests` | 9 | 24.1 |
| `core.tests.FieldGalleryPageTests` | 12 | 22.8 |

## 10. Is a golden test database or a fixture restructuring justified now?

**Golden test database: no.** Its whole benefit is the time spent creating the test database, and that is measured:
16 s in the session and 12–16 s on GitHub, once per run, against a run of 6.5–10 minutes
— 3–4 %. A golden database could save at most those seconds, and would add a second source of truth for the schema
that has to be kept in step with the migrations, in a project whose migration tests are among its most protected.
The measurements do not support it.

**Broad shared-fixture restructuring: no, not on these numbers.** Three measurements point the same way:

- Phase 0 measured it directly on `sitemcp` (accounts created once per class and image bytes memoised, on top of the
  fast hasher): 352.8 s → 346.7 s, **−1.7 %**. Most of what such a restructuring would have saved was password
  hashing, and R-01 has already removed that.
- In this phase everything that is not a test's own time — all class fixtures, all flushes and all idling together —
  is 29 % of worker time, and with four
  workers a worker-second saved is a quarter of a second of wall time.
- The time is spread over 311 classes; the 50 slowest hold 72 %. A restructuring would
  have to touch many test files, each with its own regression risk, for a few percent.

**What the measurements do support, as small separate steps (none done here):**

1. *Split `ContactSettingsMigrationTests` into two or three classes* (same tests, same assertions, different class
   boundaries) so that workers can share its 167 s. It is the one change that lowers the
   floor of a parallel run; the expected gain is tens of seconds on a 4-worker run, to be measured.
2. *Fix the intermittent reference collision* (section 3.4) — a correctness fix, not a speed one, and the one thing
   that can still turn a green suite red at random.
3. *R-17, cancel superseded pull-request runs*: no change per run, but it frees whole runs when a branch is pushed
   twice in ten minutes.
4. *Keep watching the runner record.* If GitHub's faster CPU generation becomes the norm the job is already near
   6.5 minutes; if the slower one does, about 10. Neither can be changed from the repository, and a self-hosted
   runner is out of scope and not advisable for a public repository (Phase 0, document 06).

With the full suite at 6.5–10 minutes on GitHub and inside the target, the remaining options are worth doing only
if the suite grows back; Phase 0's performance budget on counts (R-20) is the cheap way to notice that.

## 11. How the numbers were taken

- Local runs: `python manage.py test --noinput --timing …` under the Phase 0 tools
  `docs/test-audit/tools/timed_run.py` and `cpu_sampler.py`, each from an empty `DATA_DIR` and a new database.
  The baseline ran in a separate clean checkout of `main`.
- "Parallel only" used a throw-away settings module outside the repository that imports `opal.test_settings` and
  puts Django's default hashers back.
- The language probe was a throw-away runner outside the repository that recorded, for every test, the language
  active when it started and when it ended (the same method as `docs/test-audit/tools/lang_probe_runner.py`).
- GitHub figures come from the REST API (jobs, steps) and the job logs of each attempt.
- The guard check (2.4) used a disposable `git worktree`; nothing in the working checkout was mutated.

## 12. Not done in this phase, on purpose

Golden test database, self-hosted runners, selective testing, sharding, broad fixture restructuring, removal of
inherited tests, test consolidation or deletion, in-memory media storage, `--keepdb`, retries, and any change to
application logic, production or staging behaviour, the build or the deployment.
