# 16 — Limitations and open questions

This document lists what the audit could not establish, what it established only approximately, and the
decisions that belong to the operator. Nothing here was papered over elsewhere: where a number in another
document depends on one of these limitations, that document refers to the identifier below.

## 16.1 Limitations

| ID | Limitation | Effect on the conclusions | Label of affected statements |
|---|---|---|---|
| L-01 | The audit session runs Python 3.13.18; CI and the Docker image run Python 3.12 (3.12.16 in the latest CI logs). The repository's requirements were installed unchanged. | Absolute seconds differ from CI. Ratios (shares of time, relative savings) are expected to carry over; they were not re-measured on 3.12. | MEASURED here, ESTIMATED for CI |
| L-02 | The audit container is not a GitHub-hosted runner. Its serial run (1,958 s mean) is slower than five of the six CI runs of the same tests (1,239–1,899 s). | Every "target duration" for CI in 12 is an estimate derived from ratios, with the CI range stated. | ESTIMATED |
| L-03 | To keep comparisons paired under identical conditions, the instrumented profile, the fast-hasher run, the coverage run and the shuffled run executed **concurrently** on the 4-core container, as did the second wave (reverse order, in-memory media, fixture experiments). The cumulative fixture runs (EXP-A+B+D) and the mutation sample ran side by side as two single-process jobs. Only the three baselines, the parallel runs, the overhead pairs and the `--keepdb` pair ran alone. | Concurrent runs are 3–4 % slower than solo runs and noisier per test. Savings are stated as differences between runs of the same wave. | MEASURED (paired) |
| L-04 | coverage.py switches dynamic context when a test function starts, so lines executed by `setUp`, `setUpTestData` and class fixtures are attributed to the previous context or to none. 1,878 of 2,090 tests have a non-empty context. | "Tests executing a file/line" are lower bounds; per-test coverage cannot be used to prove two tests equivalent. Total coverage percentages are unaffected. | MEASURED, lower bound |
| L-05 | Objectives, scenarios, expected results, level, purpose, polarity, criticality, protection categories and parallel classes are produced by documented rules over names, docstrings and calls. | Individual rows can be wrong; aggregate proportions are indicative. The protected-test register is deliberately over-inclusive. | INFERRED |
| L-06 | The mutation sample is 20 hand-chosen single-line mutants in security-critical code, not a mutation score. | It shows that the specific guarantees mutated are (or are not) defended; it says nothing about the rest of the code base. | MEASURED (sample) |
| L-07 | Job logs were retrieved and parsed for the 60 most recent workflow runs (#104–#163) of 163; older runs contribute only API-level metadata (result, timestamps, job durations). | Step-level CI statistics cover 60 runs; the five reference runs are all inside that window. | VERIFIED for 60 runs |
| L-08 | GitHub job logs do not record the runner's CPU model, and the workflow does not print it. | The cause of the 1.05×–1.43× run-to-run variation on identical commits is attributed to runner hardware/neighbours by elimination, not by observation. | INFERRED |
| L-09 | Flakiness is assessed from 8 complete serial executions in this audit (0 failures, 0 outcome differences), four complete parallel executions (one identical, explained failure each — FND-18) and from CI history (4 failed runs of 163, none re-run; the one with a parsed log was a genuine error on a feature branch). | Absence of flakiness is supported, not proven. Rare timing-dependent failures in the 64 threaded tests cannot be excluded. | MEASURED (sample) |
| L-10 | Semantic near-duplicates (different code asserting the same behaviour) were not searched. | 07 reports only structural duplication. | NOT MEASURED |
| L-11 | The Playwright script `tests/browser/homepage_dialogs.js` was not executed in this audit and is not executed by CI. | Its current pass/fail state is unknown. | NOT MEASURED |
| L-12 | CPU and memory were measured per process, not per test. | Per-test "CPU time" is not reported; per-test wall time under a CPU-bound serial run is used as its proxy. | MEASURED (process level) |
| L-13 | Fixture experiments that require editing test files (EXP-B, EXP-D) ran on a disposable copy and on the `sitemcp` application only (828 tests). | Savings for the whole suite from R-03/R-05 are extrapolations from that subset. | MEASURED (subset), ESTIMATED (suite) |
| L-14 | `--keepdb` was measured on a small label (`catalog`), which is enough to isolate the database-creation cost. | The saving is the measured creation time (≈14–16 s); it was not re-measured on the full suite. The audit also found that a kept database is unusable after any run containing a `TransactionTestCase` (FND-35, 10 §10.4). | MEASURED |
| L-15 | Instrumentation adds overhead. Phase shares are computed inside the instrumented run and are self-consistent; absolute seconds in 05 §5.2 are for the instrumented run. | The overhead is quantified in 11 (EXP-OVH). | MEASURED |
| L-16 | Parallel and shard figures for GitHub runners are not measured there: this audit may not change the workflow. | 4-core results here show what `--parallel` does on a 4-core machine; standard GitHub-hosted runners for public repositories also expose 4 cores, but slower and noisier ones. | MEASURED here, ESTIMATED for CI |

## 16.2 Open questions for the operator

| ID | Question | Why it matters | Default assumed in the roadmap |
|---|---|---|---|
| Q-01 | May a pull request make more than one job run (a matrix of 3–4 test shards)? | Sharding is what brings the gate under 10 minutes after fixtures are fixed. On a public repository the minutes are free. | Yes |
| Q-02 | Should the deployment dispatch keep re-running the full suite when the tree is byte-identical to one that already passed on the pull request? | ≈30 minutes per deployment today. Keeping it is the conservative choice and is what CLAUDE.md describes. | Keep the full gate (R-16); revisit after Phase 5 |
| Q-03 | Is a change that reduces *executed* tests from 2,090 to 1,992 acceptable when the 98 removed executions are verified identical re-runs (07, FND-17)? | The acceptance rule "test count must not fall" needs an explicit exception for this one pull request. | Yes, as its own small pull request with the 98 identifiers listed |
| Q-04 | For the ten subclasses that inherit tests, was re-running the parent's tests ever intended (for example under a setting that was later made the default)? | If yes for any of them, that subclass needs its differing condition restored rather than the re-run removed. | Not intended |
| Q-05 | Six tests contain no assertion call (08, FND-31). Are they "must not raise" tests by intent? | If so they should say so with an explicit assertion; if not they need one. | By intent; make explicit |
| Q-06 | Should CI pin Python to the Docker image's exact minor/patch and should dependencies be locked (R-21)? | CLAUDE.md rule 6 asks for pinned dependencies; `requirements.txt` currently pins only one package exactly. Changing requirements is outside this audit. | Separate task |
| Q-07 | Should the Playwright script become a CI job (R-15)? | It is the only browser-level check and it is not gating anything today. | Yes, non-blocking first |
| Q-08 | Is a nightly or weekly scheduled workflow acceptable (shuffled order, coverage, mutation sample)? | Moves the expensive quality checks off the pull-request path. | Yes, weekly |

## 16.3 What would raise confidence further

1. Re-run `audit_runner.py` once on a GitHub-hosted runner (a temporary workflow on a branch) to replace the
   L-01/L-02 estimates by measurements.
2. Print `lscpu` and `nproc` in the test job (R-19) for a month to turn L-08 from inference into observation.
3. Run the shuffled order weekly with a rotating seed (R-12) to accumulate evidence on L-09.
4. Extend the mutation sample to every refusal branch in `sitemcp/publication.py`, `sitemcp/unpublication.py`
   and `sitecontent/permissions.py` (L-06).
