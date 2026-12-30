# 10 — Isolation and parallel-execution readiness

All runs: commit `f6ad043`, PostgreSQL 17.12, 4-core audit container, nothing else running during the
parallel runs. `tblib` was supplied from an isolated `pip --target` directory on `PYTHONPATH`; it was **not**
added to `requirements.txt`. Raw logs are summarised by `tools/collect_runs.py`.

## 10.1 The earlier error: `TypeError: cannot pickle 'traceback' object` (reproduced, root cause confirmed)

| Step | Observation | Evidence |
|---|---|---|
| Is `tblib` installed in the test environment? | **No.** `import tblib` raises `ModuleNotFoundError`; it is not in `requirements.txt` and CI installs only that file | VERIFIED |
| `manage.py test --noinput --parallel 4` without tblib | Aborted after 92 s with `multiprocessing.pool.RemoteTraceback` → `TypeError: cannot pickle 'traceback' object`, preceded by Django's hint "In order to see the traceback, you should install tblib" | MEASURED (run PAR4_notblib) |
| Same command with tblib importable | Ran all 2,090 tests; **one real test failure was reported with a readable traceback** | MEASURED (run PAR4) |

**FND-13 — The suite runs in a single process although it is parallel-capable; the pickle error that stopped
earlier attempts is not a bug in the tests or in Django, but Django's way of failing when a test fails inside a
worker process and the traceback cannot be sent to the parent (VERIFIED).** Without `tblib`
the first failing test in any worker aborts the whole run and hides which test failed. The error therefore
always means "some test failed under parallel execution". With `tblib` the underlying failure is visible:

### FND-18 — One hidden order dependency, exposed by parallel distribution (MEASURED, reproduced serially)

`core.test_contact_hours.WorkingHoursValidationTests.test_every_weekday_is_offered_saturday_first` asserts that
the first weekday choice label equals `"Saturday"`. The label is a lazily translated string, so its value
depends on the language active in the process. `LocaleMiddleware` activates Arabic for `/ar/…` requests and
nothing deactivates it afterwards in a test process. When the test that happens to run immediately before in
the same process ended on an Arabic request, the label reads `'السبت'` and the assertion fails:

```
AssertionError: 'السبت' != 'Saturday'
```

Reproduced without parallelism, on a fresh database, with two tests (and a passing control):

```bash
python manage.py test --noinput \
  core.test_contact_hours.ContactPageHoursTests.test_the_times_stay_left_to_right_on_the_arabic_page \
  core.test_contact_hours.WorkingHoursValidationTests.test_every_weekday_is_offered_saturday_first   # FAILED (failures=1)
python manage.py test --noinput \
  core.test_contact_hours.WorkingHoursValidationTests.test_every_weekday_is_offered_saturday_first   # OK
```

**Confirmed inside parallel runs with an out-of-tree probe** (`tools/lang_probe_runner.py`, which logs the
language every test inherits from its predecessor in the same process and can reset it — no test file edited):

| Run (`--parallel 4`, all 2,090 tests) | Language the failing test inherited | Test that left that language active | Tests in between that did not change it | Tests starting with Arabic inherited | Result |
|---|---|---|---|---|---|
| Probe only (PAR4_langprobe) | `ar` | `ContactButtonsTests.test_whatsapp_number_is_in_one_data_attribute_and_in_no_link_or_text` | 5 | 107 of 2090 | FAILED (failures=1) — test_every_weekday_is_offered_saturday_first |
| Probe + language reset before every test (PAR4_langreset) | `en` | — (reset before each test) | — | 67 of 2090 (left by the immediately preceding test, then reset) | **OK**, 2090 tests, 639.4 s (run alongside another job) |

So the leak is routine — tests regularly start with Arabic still active from an earlier test — and harmless
for all but this one test. With the language reset, **the complete suite is green under
`--parallel 4`**: no other parallel-only failure exists on this machine (MEASURED).

It passes in the default order, in reverse order and under `--shuffle 20261228` only because in those orders
its predecessor left English active. It is a test-isolation defect, not an application defect: the model's
choices are correct. The fix (for Phase 3, R-26) is one line in the test — read the label inside
`translation.override("en")` — and, more generally, resetting the active language between tests in a shared
base class or runner. **This single test is, on the evidence, what stood between the suite and a clean
parallel run, and is very probably what produced the pickle error seen before.**

## 10.2 Parallel runs

| Run | Flag | Tests | Test phase (s) | Speed-up vs serial mean (1958 s) | Result | CPU / wall | Peak RSS per process (MB) | Note |
|---|---|---|---|---|---|---|---|---|
| Serial baseline (mean of 3) | *(none)* | 2090 | 1958.0 | 1.00× | OK | 0.77 | 477 | 05 §5.1 |
| PAR4_notblib | `--parallel 4` |  | aborted after 92 s | — | aborted | 2.384 | 194.6 | No tblib: aborted with the pickle error |
| PAR4 | `--parallel 4` | 2090 | 518.5 | 3.78× | FAILED (failures=1) | 2.733 | 407.0 | tblib available. Failure: test_every_weekday_is_offered_saturday_first |
| PAR2 | `--parallel 2` | 2090 | 899.6 | 2.18× | FAILED (failures=1) | 1.576 | 453.7 | Failure: test_every_weekday_is_offered_saturday_first |
| PARauto | `--parallel auto` | 2090 | 504.9 | 3.88× | FAILED (failures=1) | 2.764 | 408.8 | auto = number of cores. Failure: test_every_weekday_is_offered_saturday_first |
| PAR4_fasthash | `--parallel 4 + test-only fast hasher` | 2090 | 392.9 | 4.98× | FAILED (failures=1) | 2.181 | 391.5 | Cumulative A + I. Failure: test_every_weekday_is_offered_saturday_first |
| PAR4_langprobe | `--parallel 4 + language probe` | 2090 | 608.2 | 3.22× | FAILED (failures=1) | 2.367 | 395.0 | Ran alongside another job (time not comparable). Failure: test_every_weekday_is_offered_saturday_first |
| PAR4_langreset | `--parallel 4 + language reset before each test` | 2090 | 639.4 | 3.06× | OK | 2.271 | 475.2 | Ran alongside another job (time not comparable). **All 2,090 tests pass** |

`--parallel 1` is Django's serial code path (no worker pool, no cloning) and is identical to the baseline
command, so the three baselines stand for it. Database handling under `--parallel N`: the test database is
created and migrated once (15.167 s) and cloned per worker with PostgreSQL's template copy
(0.06–0.32 s per clone, MEASURED), so database setup does not grow with the number of workers.

**FND-19 — Apart from FND-18 the suite is parallel-safe as it stands on a 4-core machine (MEASURED).** No other
test failed in any parallel run; in particular the migration tests, the threaded concurrency tests and the
tests writing to the shared `DATA_DIR` all passed alongside each other. The classifications below are
therefore conservative: they mark what *can* collide in principle, not what did.

## 10.3 Order independence

| Order | Run | Tests | Result | Evidence |
|---|---|---|---|---|
| Default | base1–3, P1 | 2,090 | OK ×4 | MEASURED |
| `--shuffle 20261228` | SHUF | 2,090 | OK | MEASURED |
| `--reverse` | P2_reverse | 2090 | OK | MEASURED |
| Class distribution over 4 worker processes | PAR4 | 2,090 | 1 failure (FND-18) | MEASURED |

Two alternative orders did not expose FND-18; the parallel distribution did. One shuffle seed is weak evidence
of order independence — hence R-12 (a scheduled run with a rotating seed).

## 10.4 Shared-state review

| Aspect | Finding | Evidence | Consequence for parallel runs |
|---|---|---|---|
| Database isolation | `TestCase`: class atomic + savepoints. `TransactionTestCase`: `TRUNCATE` flush per test. Under `--parallel` each worker has its own cloned database | VERIFIED / MEASURED | Safe |
| Shared files | **FND-10/FND-11.** Every test writes media and private batch files under one `DATA_DIR` on disk (11,334 storage saves per run); nothing is deleted, one run leaves ≈12,000 files / ≈499 MB. Workers share the directory. File names are derived from uploads plus Django's collision suffix, so writers do not overwrite each other, but a test that lists or counts a directory could see another worker's files | MEASURED (file counts after each run) | No collision observed; make it per worker and clean it (R-09) before relying on it |
| Temporary directories | 4 uses of `tempfile` in tests, each creating its own unique directory; `core/test_contact_migrations.py` overrides `DATA_DIR` per test with one | VERIFIED | Safe |
| Global caches | No `CACHES` setting, no `lru_cache`/`functools.cache` in application code, no cache use in tests. Django's ContentType and Site caches are per process | VERIFIED | Safe |
| Active language (thread-local) | Leaks from one test to the next within a process — **FND-18** | MEASURED | One test affected; fix with R-26 |
| Class-level mutable state | None found in test classes (module-level helper functions only build local lists) | VERIFIED | Safe |
| Global settings | Always changed through `override_settings` / `self.settings()` (201 classes, 248 per-test uses); no bare assignment to `settings.X` | VERIFIED | Safe |
| Environment variables | No test mutates `os.environ`; five tests start a subprocess with an explicit environment | VERIFIED | Safe |
| Shared ports | No `LiveServerTestCase`, no sockets bound | VERIFIED | Safe |
| Threading | 64 `TransactionTestCase` tests race real threads on purpose, each thread with its own connection to the worker's database (120 tests start 1,365 threads in all, FND-12) | MEASURED | Passed under 4 workers; raises PostgreSQL connection count (RSK-10) |
| `TransactionTestCase` | 119 tests; flush is per worker database | MEASURED | Safe; expensive |
| Migration tests | 39 tests in 8 classes rewrite the schema of their worker's database and restore it in `addCleanup` | VERIFIED / MEASURED | Safe per worker; they bound the longest worker or shard |
| Test-order dependencies | One (FND-18) | MEASURED | Fix before enabling `--parallel` |
| `--keepdb` | **Unsafe with this suite (FND-35).** After any run that includes a `TransactionTestCase`, the kept database has been flushed (`TRUNCATE`) and no longer holds the rows that migrations create, such as Wagtail's root collection; the next `--keepdb` run fails in `setUpClass` (`'NoneType' object has no attribute 'id'` in `seed_site`). Reproduced with two consecutive `--keepdb catalog` runs (EXP-L); it had also invalidated the first mutation-sample attempt, which was therefore repeated on fresh databases | MEASURED | Do not combine `--keepdb` with labels that include `TransactionTestCase` |

## 10.5 Classification of test classes

Per class in `data/parallel-readiness.csv` (317 rows); per test in the inventory column *Parallel execution
compatibility*.

| Classification | Classes | Tests | Class time (s) | Meaning here |
|---|---|---|---|---|
| Parallel safe | 101 | 634 | 298 | No shared resource touched |
| Parallel safe with isolation changes | 206 | 1397 | 1359 | Passed in parallel as is; writes to the shared `DATA_DIR`, relies on its own worker database, or (one class) reads the active language |
| Requires serialization | 10 | 59 | 367 | Rewrites the schema: must never share a *database* with another running test. Django's per-worker clones already guarantee that; under sharding give them their own shard |
| Requires further investigation | 0 | 0 | 0 | Failed in an alternative order or in parallel without a confirmed root cause |

## 10.6 What limits the speed-up

| Observation | Value | Evidence |
|---|---|---|
| Speed-up at 4 workers | 3.78× | MEASURED |
| CPU used / wall at 4 workers | 2.733 cores busy on average | MEASURED |
| Largest indivisible unit (Django distributes whole classes) | `ContactSettingsMigrationTests`: 14 tests, 177–202 s serial | MEASURED |
| Fixed cost independent of workers | database creation ≈15 s | MEASURED |
| Speed-up at 2 workers | 2.18× — slightly more than 2. Not investigated; the run-to-run noise of the parallel runs is ≈3 % (4 workers: 518 s and 505 s for the same configuration), so treat the figure as "about 2×" | MEASURED |

The speed-up is close to the number of cores because the workload is CPU-bound Python with little contention on
PostgreSQL. It will not continue to scale: with more workers the single 3-minute migration class becomes the
whole run (12 §12.6).

## 10.7 Readiness verdict

**Ready after two small prerequisites.** (1) Fix the one order-dependent test (R-26). (2) Install `tblib` in the
test job so a failure is reported instead of aborting (part of R-10). Recommended but not blocking: per-worker
`DATA_DIR` with cleanup (R-09). GitHub-hosted runners were not measured (L-16); the first parallel CI runs
should be observed for ten consecutive green results before the flag is relied on (15 §15.3).
