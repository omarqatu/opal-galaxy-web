# 06 — GitHub Actions and CI/CD analysis

Audited commit `f6ad043` · workflow file `.github/workflows/deploy.yml` (the only workflow) ·
data: [`data/ci-history.csv`](data/ci-history.csv) (163 runs; step timings and logs parsed for the latest 60, runs #104–#163) ·
tool: [`tools/ci_collect.py`](tools/ci_collect.py). Nothing in the workflow was changed.

## 6.1 Workflow as it stands (VERIFIED)

```mermaid
flowchart LR
  PR[pull_request<br/>any branch, any path] --> T
  WD[workflow_dispatch<br/>input deploy=true] --> T
  T[test<br/>ubuntu-latest + postgres:17-alpine service<br/>pip install → makemigrations --check → manage.py test --noinput]
  T -->|only workflow_dispatch| B[build<br/>buildx, GHCR push, GHA layer cache]
  B -->|only workflow_dispatch and deploy=true| D[deploy<br/>POST Coolify webhook]
```

| Property | Value | Source |
|---|---|---|
| Triggers | `pull_request` (no branch or path filter, default activity types) and `workflow_dispatch` | `deploy.yml:3-10` |
| Jobs | `test` → `build` (`needs: test`, dispatch only) → `deploy` (`needs: build`, dispatch and `inputs.deploy`) | `deploy.yml:17-76` |
| Runner | `ubuntu-latest`, resolved to image `ubuntu-26.04` version `20261214.36.1` in all 60 parsed runs | job logs |
| Runner resources | GitHub-hosted standard runner for a **public** repository (`"private": false` from the REST API). CPU model and core count are not printed by any step: **NOT MEASURED** | REST `repos/…` |
| Python | `3.12` requested; `3.12.16` installed in all 60 runs | `deploy.yml:33`, logs |
| Dependencies | Version **ranges** in `requirements.txt` (only `phonenumbers` is pinned); resolved to Django 5.2.20, Wagtail 7.0.10, psycopg 3.2.13 in all 60 runs | logs |
| pip cache | `actions/setup-python` `cache: pip`; restored in all 60 runs | logs |
| Concurrency control | none (no `concurrency:` key) | `deploy.yml` |
| Test command | `python manage.py test --noinput` — serial, one process, no `--parallel`, no `--keepdb` | `deploy.yml:36` |
| Browser test | `tests/browser/homepage_dialogs.js` (Playwright) is not run by any job | `tests/browser/README.md:5` |

## 6.2 Run history (MEASURED from the REST API and job logs)

Seconds unless stated. "unittest" is the suite's own `Ran N tests in S s`. "s/test" = unittest ÷ tests.

| Run | Created (UTC) | Commit | Trigger | Tests | Queue | PG init | pip | migr. check | unittest | Build job | Deploy job | Workflow | s/test |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| [#163](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52333525395) | 2026-12-28 16:09 | `f6ad043` | dispatch | 2090 | 7.0 | 12 | 13 | 2 | 1820 | 126.0 | 5.0 | 2027 | 0.871 |
| [#162](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52326877638) | 2026-12-28 15:32 | `5c1fff1` | dispatch | 2090 | 7.0 | 11 | 13 | 2 | 1774 | 26.0 | 10.0 | 1896 | 0.849 |
| [#161](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52309266504) | 2026-12-28 13:54 | `16babe4` | PR | 2090 | 8.0 | 12 | 14 | 2 | 1899 | – | – | 1967 | 0.909 |
| [#160](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52267248909) | 2026-12-28 09:34 | `7c302d6` | PR | 2090 | 8.0 | 12 | 13 | 2 | 1837 | – | – | 1906 | 0.879 |
| [#159](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52261175467) | 2026-12-28 08:56 | `5c1fff1` | dispatch | 2090 | 6.0 | 15 | 8 | 2 | 1239 | 32.0 | 3.0 | 1346 | 0.593 |
| [#158](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52186503584) | 2026-12-27 23:13 | `7ad0d07` | PR | 2090 | 14.0 | 13 | 9 | 2 | 1338 | – | – | 1405 | 0.640 |
| [#157](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52149798234) | 2026-12-27 18:06 | `78f0d0c` | PR | 2045 | 8.0 | 15 | 11 | 2 | 1726 | – | – | 1790 | 0.844 |
| [#156](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52070003752) | 2026-12-27 06:38 | `d0c2ddf` | dispatch | 1932 | 7.0 | 12 | 13 | 2 | 1574 | 43.0 | 4.0 | 1698 | 0.815 |
| [#155](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52065598502) | 2026-12-27 05:55 | `b9268f4` | PR | 1932 | 7.0 | 11 | 13 | 3 | 1648 | – | – | 1712 | 0.853 |
| [#154](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52027936390) | 2026-12-26 23:55 | `489d848` | PR | 1901 | 8.0 | 11 | 14 | 2 | 1537 | – | – | 1599 | 0.808 |
| [#153](https://github.com/omarqatu/opal-galaxy-web/actions/runs/52013967313) | 2026-12-26 21:51 | `6371df1` | PR | 1836 | 18.0 | 13 | 9 | 2 | 1090 | – | – | 1162 | 0.594 |
| [#152](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51928077832) | 2026-12-26 09:26 | `683bb61` | dispatch | 1678 | 7.0 | 15 | 11 | 2 | 1066 | 47.0 | 4.0 | 1191 | 0.635 |
| [#151](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51904288915) | 2026-12-26 05:40 | `1c479b3` | PR | 1678 | 7.0 | 12 | 9 | 2 | 1000 | – | – | 1057 | 0.596 |
| [#150](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51875917570) | 2026-12-26 01:13 | `8a6346c` | PR | 1645 | 7.0 | 16 | 11 | 2 | 1325 | – | – | 1386 | 0.805 |
| [#149](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51852683182) | 2026-12-25 21:46 | `11feecd` | PR | 1515 | 6.0 | 15 | 11 | 1 | 844 | – | – | 904 | 0.557 |
| [#148](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51846828032) | 2026-12-25 20:56 | `69f5cb6` | PR | 1514 | 6.0 | 15 | 10 | 2 | 836 | – | – | 894 | 0.552 |
| [#147](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51840252798) | 2026-12-25 20:00 | `7260749` | PR | 1498 | 7.0 | 16 | 11 | 2 | 863 | – | – | 927 | 0.576 |
| [#146](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51834630547) | 2026-12-25 19:12 | `8989352` | PR | 1480 | 6.0 | 15 | 8 | 1 | 821 | – | – | 869 | 0.555 |
| [#145](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51819179712) | 2026-12-25 17:05 | `ce4efa2` | PR | 1444 | 7.0 | 15 | 10 | 2 | 835 | – | – | 889 | 0.578 |
| [#144](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51814768100) | 2026-12-25 16:29 | `5eb9ff8` | PR | 1398 | 14.0 | 11 | 9 | 2 | 739 | – | – | 802 | 0.529 |
| [#143](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51807902417) | 2026-12-25 15:34 | `dc543db` | PR | 1360 | 12.0 | 16 | 11 | 2 | 953 | – | – | 1019 | 0.701 |
| [#142](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51801977476) | 2026-12-25 14:46 | `ed3e3d7` | PR | 1348 | 7.0 | 11 | 13 | 2 | 954 | – | – | 1014 | 0.708 |
| [#141](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51797000503) | 2026-12-25 14:06 | `9a1648c` | PR | 1347 | 7.0 | 15 | 12 | 2 | 958 | – | – | 1019 | 0.711 |
| [#140](https://github.com/omarqatu/opal-galaxy-web/actions/runs/51784127837) | 2026-12-25 12:20 | `a8d0bda` | PR | 1337 | 7.0 | 16 | 12 | 1 | 803 | – | – | 864 | 0.601 |

All 163 runs are in the CSV. The five reference runs named in the assignment are confirmed exactly:
runs #152 = 1,678 tests / 1,065.638 s; #156 = 1,932 / 1,573.839 s; #159 = 2,090 / 1,239.240 s;
and #162 = 2,090 / 1,774.253 s; #163 = 2,090 / 1,820.346 s.

Aggregates over the 60 parsed runs: queue 6–25 s (mean 8.5); container initialisation 10–18 s (mean 13.7);
checkout 1–4 s; setup-python 1–6 s; `pip install` 8–14 s (mean 11.3); migration check 1–3 s; build job
23–126 s (mean 41, 18 runs); deploy job ≈5 s. **The `manage.py test` step is on average 91.7 % of the whole
workflow duration**; everything else together is under one minute per run. Over all 163 runs the workflow
consumed 20.97 runner-hours. 159 succeeded, 4 failed, none was re-run (`run_attempt` = 1 everywhere).

![CI: suite duration and size, runs #104–#163](charts/ci-history.png)

## 6.3 Findings

### FND-20 — The same commit takes 1.05× to 1.43× as long from one run to the next (VERIFIED)
- **Evidence:** `ci-history.csv`. Commit `5c1fff1`: run #159 = 1,239.2 s, run #162 = 1,774.3 s (same SHA, same
  runner image version, same Python and dependency versions, both `workflow_dispatch`, 6.6 hours apart).
  Commit `7506d30`: #124 = 453.4 s, #123 = 617.5 s, #122 = 632.2 s. Commit `68903e6`: 549.4 s vs 575.2 s.
- **Observed behavior:** For `5c1fff1` the slower run is slower by an almost constant factor at every point where
  the two logs can be aligned (output is block-buffered, so there are three alignment points): 1.53× after
  439 s, 1.51× after 790 s and 1.43× at the end.
- **Engineering interpretation:** identical code, image and dependencies rule out a workload difference.
  A uniform ratio rules out a single stalled test, a slow database start or a cache miss, and matches a host that is
  simply slower per core (different hardware generation or a busier host). The suite is single-threaded and
  CPU-bound (see `05-performance-baseline.md`, FND-01/FND-02), which makes it maximally sensitive to per-core speed.
  **INFERRED**: the runner's CPU model is not recorded in any log, so "different hardware" is a hypothesis, not a
  measurement. It can be settled without changing the test workflow's behaviour by printing `lscpu` in a future
  PR (R-19).
- **Risk:** timing comparisons between two CI runs are unreliable below ±45 %; a real 20 % regression is invisible.
- **Recommendation:** R-19 (record runner CPU), R-20 (performance budget on a noise-robust metric: statement count
  and hash count per test, not seconds).
- **Confidence:** High for the variability; Medium for its cause.

### FND-21 — Equal test counts did not mean equal workload across the six 2,090-test runs (VERIFIED)
- **Evidence:** runs #158–#163 all report 2,090 tests: 1,337.8, 1,239.2, 1,836.5, 1,898.9, 1,774.3, 1,820.3 s
  (mean 1,651 s, population σ 261 s). They cover four different commits (`7ad0d07`, `5c1fff1`, `7c302d6`,
  `16babe4`/`f6ad043`). #161 and #163 have **identical tree hashes** (`5bc4e38`) and differ by 4 %;
  #159 and #162 are the same commit and differ by 43 %.
- **Interpretation:** the spread is dominated by runner speed (FND-20), not by code. No dependency, image or Python
  change occurred inside the window.
- **Confidence:** High.

### FND-22 — Every deployment re-runs the complete suite on content that was already tested (VERIFIED)
- **Evidence:** Git tree hashes from the REST API. PR head `16babe4` (run #161, 1,899 s) and main `f6ad043`
  (run #163, 1,820 s) both have tree `5bc4e386`; `b9268f4` (#155) and `d0c2ddf` (#156) both have tree
  `e6766aa0`; `1c479b3` (#151) and `683bb61` (#152) both have tree `6eb82052`.
- **Observed behavior:** `build` needs `test`, and `workflow_dispatch` is the only way to build, so each
  deployment waits for a second full, serial run of byte-identical sources. In the three cases above that second run
  cost 30.3, 26.2 and 17.8 minutes before the image build could start.
- **Interpretation:** the second run is not worthless — it is the only run on `main` itself and the only gate in
  front of the image — but for squash merges of an up-to-date branch it re-proves a tree that is already proven.
- **Risk of changing it:** a branch that was *not* up to date with `main` has a different merged tree; skipping the
  test there would deploy untested content. Any shortcut must compare tree hashes, not PR status.
- **Recommendation:** R-16 (keep the gate, make it fast first; only then consider a tree-hash reuse rule).
- **Confidence:** High.

### FND-23 — Superseded pull-request pushes keep running to completion (VERIFIED)
- **Evidence:** `deploy.yml` has no `concurrency` group. 105 of 163 runs are `pull_request` runs over 31
  branches; `feature/premium-redesign` alone has 29, several `claude/*` branches have 4–7.
- **Interpretation:** when two pushes land within 30 minutes the first run's result is obsolete but still occupies a
  runner. For a public repository this costs no money; it costs queue slots and attention.
- **Recommendation:** R-17 (`concurrency: { group: test-${{ github.ref }}, cancel-in-progress: true }` for
  `pull_request` only; never for `workflow_dispatch`, where a cancelled run could be a cancelled deployment).
- **Confidence:** High.

### FND-24 — Documentation-only changes run the full suite (VERIFIED)
- **Evidence:** `on: pull_request:` has no `paths`/`paths-ignore`. This audit's own pull request, which touches
  only `docs/test-audit/`, triggers the ~30-minute suite.
- **Risk of changing it:** `core/test_leads.py` (`DocumentationTests`) and other tests read repository documents, so
  `docs/**` is not safely ignorable as a whole. A path filter also interacts badly with required status checks.
- **Recommendation:** R-18 (low priority; evaluate only after the suite is fast).
- **Confidence:** High.

### FND-25 — Dependency installation, caching and container start are not bottlenecks (MEASURED)
- **Evidence:** pip cache restored in 60/60 runs; `pip install` 8–14 s; PostgreSQL service 10–18 s; build job
  mean 41 s with the GHA layer cache (one outlier of 126 s, 91 s of which was "Set up job" waiting, not building).
- **Interpretation:** experiment K ("dependency caching") has at most ~10 s of headroom per run (0.6 % of a
  1,650 s run). Docker layer caching is already in place and effective.
- **Recommendation:** none; do not spend effort here.
- **Confidence:** High.

### FND-26 — The CI environment is not pinned and differs from production's Python patch level and from audit sessions (VERIFIED)
- **Evidence:** `requirements.txt` uses ranges (`Django>=5.2,<5.3`, `wagtail>=7.0,<7.1`, …); CI resolves them at
  run time (5.2.20 / 7.0.10 today). `ubuntu-latest` is a moving label (currently 26.04). The Dockerfile builds on
  `python:3.12-slim` and resolves the same ranges again at image build time, i.e. possibly to different versions
  than the test job used minutes earlier. `CLAUDE.md` rule 6 asks for pinned dependencies.
- **Risk:** a new Django or Wagtail patch release changes test timing or behaviour between two runs of the same
  commit with no diff to explain it; the tested and the shipped dependency sets can differ.
- **Recommendation:** R-21 (lock file used by both CI and the Dockerfile). Out of scope for this audit to change.
- **Confidence:** High.

### FND-27 — Average cost per test rose from ≈0.55 s to ≈0.85 s while the suite doubled (MEASURED)
- **Evidence:** s/test column: #121 0.512, #139 0.552, #145 0.578, #151 0.596, #157 0.844, #163 0.871.
  Tests grew from 911 (#113, 23 Dec) to 2,090 (#163, 28 Dec).
- **Interpretation:** partly runner noise (FND-20), but the step from ≈0.58 to ≈0.85 coincides with the Content MCP
  and catalogue-expansion suites (#153–#158, +412 `sitecontent` tests), whose per-test cost is above the earlier
  average (see module table in `05-performance-baseline.md`). The suite's duration is growing faster than its size.
- **Confidence:** Medium (confounded by FND-20).

## 6.4 Evaluation of the options named in the assignment

| Option | Assessment for this repository | Basis |
|---|---|---|
| Workflow triggers | Adequate; missing only a PR concurrency group (FND-23) | VERIFIED |
| Redundant executions | PR pushes (FND-23) and the dispatch re-run (FND-22) | VERIFIED |
| PR / deployment duplication | Yes, by design; identical trees re-tested (FND-22) | VERIFIED |
| Dependency caching | Already effective; ≤10 s headroom (FND-25) | MEASURED |
| Docker layer caching | Already effective (build mean 41 s) | MEASURED |
| Runner variability | 1.05×–1.43× for identical commits (FND-20) | MEASURED |
| Job dependencies / sequential jobs | `test → build → deploy` is the correct order; `build` could start in parallel with `test` and only *push/deploy* after it, saving ≈40 s — negligible next to the test step | INFERRED |
| Parallel execution | Largest available lever after fixture cost; see `10-parallel-readiness.md` and EXP-I | MEASURED there |
| Test sharding | Feasible with a job matrix once parallel-safe; needs no extra infrastructure on a public repository | see `12-target-architecture.md` |
| GitHub-hosted runners | Free for this public repository; noisy (FND-20) | VERIFIED |
| Self-hosted runner | Removes the noise and could be faster per core, but a self-hosted runner on a **public** repository executes pull-request code from forks unless fork PRs are locked down; it must never share a host with the Coolify production server | Risk RSK-12 |
| Dedicated isolated test infrastructure | Not justified by the measurements: the suite's cost is in its own fixtures, not in the infrastructure | FND-01, FND-25 |

**Operational cost.** GitHub-hosted standard runners are not billed for public repositories, so the monetary cost
of today's pipeline is zero and stays zero under sharding. The real costs are (a) 20–32 minutes of waiting per
pull-request push, (b) the same again before every deployment, and (c) ≈21 runner-hours consumed in 19 days.
If the repository were made private, the same minutes would become billable against the plan's quota; that would
change the ranking of FND-22 and FND-23, not of the fixture work.
