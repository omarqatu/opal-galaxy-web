# 12 — Target architecture: proposed future test execution strategy

This is a proposal for later phases. Nothing in it has been implemented; every duration is labelled as
measured in the audit container, or estimated for GitHub runners with the arithmetic shown.

## 12.1 Principles derived from the evidence

1. **The complete regression suite stays the mandatory gate** for every pull request and before every build
   and deployment. The plan makes that gate fast; it does not make it smaller.
2. **No reduced "fast subset" as a merge gate.** Three measurements argue against it: business-critical (P0)
   tests are 45.7 % of tests but 70.0 % of time, so a "P0 only" gate saves little; the cheap tests are the
   unimportant ones (P3: 15.7 s); and the core modules are executed by more than half of all tests (FND-09), so
   selecting tests by changed files selects nearly everything for the files that matter.
3. **Spend effort where time is**: fixtures (52 % of the run) and idle cores (3 of 4), in that order.
4. **Measure by counts, gate by outcomes.** Seconds vary 1.05×–1.43× between identical CI runs (FND-20);
   hash calls, SQL statements and fixture builds do not.
5. **Expensive verification that does not need to block a merge moves to a schedule**: alternative orders,
   coverage, the mutation sample.

## 12.2 Proposed architecture

```mermaid
flowchart TB
  DEV["Developer / Claude Code session<br/>targeted labels, PostgreSQL 17, fast hasher, --parallel"] -->|push branch| PR
  subgraph PR["pull_request — blocking"]
    direction LR
    M0[makemigrations --check]
    T1["Full regression suite<br/>all tests, PostgreSQL 17<br/>--parallel 4 in one job<br/>(or 3–4 shards, later)"]
    BR["Browser check (Playwright)<br/>informational first"]
    M0 --> T1
  end
  PR -->|Omar reviews and merges| MAIN[main]
  MAIN -->|Actions → Run workflow| DEP
  subgraph DEP["workflow_dispatch — blocking"]
    direction LR
    T2["Full regression suite<br/>same command as PR"] --> B[build image → GHCR] --> D[deploy → Coolify]
  end
  subgraph WK["schedule: weekly — informational, alerts"]
    direction LR
    W1["Serial run, default order"]
    W2["--shuffle, rotating seed<br/>--reverse"]
    W3["Coverage ≥ baseline"]
    W4["Mutation sample"]
    W5["Count budgets:<br/>hashes, SQL per test,<br/>fixture builds, test count"]
  end
  MAIN -.-> WK
  classDef gate fill:#e7ecf5,stroke:#1f2a44
  class T1,T2 gate
```

## 12.3 Execution matrix

| Test group | Trigger | Required environment | Expected duration | Blocking? | Dependencies | Coverage guarantee | Failure handling |
|---|---|---|---|---|---|---|---|
| **Developer fast feedback** — the class or module being edited | Manual, in the session | PostgreSQL 17 (`postgres:17-alpine`), requirements installed | Seconds to ≈1 min per module after Phase 1 (today: 0.4–3.4 min per module, MEASURED module totals) | Informational | None | Only the selected labels | Fix before pushing |
| **Targeted local testing** — one application (`core`, `sitemcp`, `sitecontent`, `catalog`) | Manual, before push | Same; `--parallel` | `sitemcp` today 13 min serial (MEASURED under load); ≈2 min after Phases 1–3 (ESTIMATED) | Informational | None | One application | Fix before pushing |
| **Pre-push check (CLAUDE.md rule 1)** — full suite + `makemigrations --check` | Manual, before every push | Same | Today 33 min here; after Phase 1 ≈23 min; after Phase 3 ≈7 min (MEASURED: 393 s) | Required by project rules | None | Complete | Do not push |
| **Pull-request validation = full regression** — all tests | `pull_request` (each push; superseded runs cancelled, R-17) | GitHub-hosted runner, PostgreSQL 17 service, Python as the Docker image | Today 21–32 min; targets in 12.5 | **Blocking** | `makemigrations --check` first | Complete: every test, PostgreSQL 17 | Red check; author fixes; no re-run-until-green |
| **Migration testing** — the 58 migration-purpose tests (39 `TransactionTestCase`, 8 classes) | Inside the full suite, always | Own worker database (automatic under `--parallel`) or own shard | ≈300–340 s of test work serial (MEASURED); bounds the longest worker | **Blocking** | None | Forward, reverse and data preservation on a populated schema | As full suite |
| **Security testing** — the 1,324 protected tests (09) | Inside the full suite, always; never a separate, skippable job | As full suite | Included | **Blocking** | None | All 18 protection categories | As full suite; a change to a protected test needs the safeguards of 09 §9.4 |
| **Pre-deployment testing** — full regression again on `main` | `workflow_dispatch` (Omar: Actions → Run workflow) | As pull request | Same as the pull-request gate | **Blocking** for `build` and `deploy` | None | Complete, on the exact commit being built | Deployment does not start |
| **Browser testing** — `tests/browser/homepage_dialogs.js` | `pull_request`, separate job (R-15) | Runner with Chromium/Playwright, app served against the PostgreSQL service | ≈1–2 min (ESTIMATED; not run in this audit) | Informational until 10 consecutive green runs, then blocking | Built app | Home-page dialogs in a real browser | Report; do not block merges until stable |
| **Scheduled comprehensive testing** — serial default order, `--shuffle <rotating seed>`, `--reverse`, coverage, mutation sample, count budgets | `schedule` weekly (R-12, R-20) | As pull request, plus `coverage` and `tblib` installed in the job only | ≈30–40 min serial equivalents each today; ≈15 min each after Phase 1 (ESTIMATED) | Informational: opens an issue / notifies on failure; coverage threshold becomes blocking once stable | None | Order independence, coverage ≥ baseline (93.0 % / 85.5 %), 20 mutants | Investigate within the week; a new order-dependent test is fixed, never skipped |
| **Parallel workers** | Configuration of the full suite | 4-vCPU runner; `tblib` | See 12.5 | — | R-26, R-09 | Same tests, different distribution | A parallel-only failure is reproduced serially (as FND-18 was) |
| **Test sharding** | Configuration of the full suite, only if needed | Job matrix, N runners | See 12.4 | — | Reconciliation job: shard counts must sum to the discovered total | Complete only if the reconciliation passes | A missing shard fails the workflow |

## 12.4 Shard model (ESTIMATED from measured class totals)

`tools/shard_model.py` packs whole classes longest-first. Each shard additionally pays ≈16 s for database
creation and, on GitHub, ≈53 s of job start-up (06). "Dedicated" puts the eight migration classes alone in
shard 1.

| Suite | Shards | Migration classes dedicated | Longest shard, test work (s) | + database (s) | Total runner-seconds |
|---|---|---|---|---|---|
| Unchanged | 2 | no | 1011.5 | 1027.8 | 2055.7 |
| Unchanged | 3 | no | 674.3 | 690.7 | 2072.0 |
| Unchanged | 4 | no | 506.1 | 522.4 | 2088.3 |
| Unchanged | 4 | yes | 573.7 | 590.0 | 2088.3 |
| Unchanged | 6 | no | 337.3 | 353.7 | 2121.0 |
| Unchanged | 8 | no | 253.3 | 269.7 | 2153.7 |
| With fast hasher (R-01) | 2 | no | 724.7 | 741.4 | 1482.8 |
| With fast hasher (R-01) | 3 | no | 483.1 | 499.8 | 1499.5 |
| With fast hasher (R-01) | 4 | no | 362.3 | 379.1 | 1516.2 |
| With fast hasher (R-01) | 4 | yes | 369.2 | 386.0 | 1516.2 |
| With fast hasher (R-01) | 6 | no | 241.6 | 258.3 | 1549.7 |
| With fast hasher (R-01) | 8 | no | 202.0 | 218.7 | 1583.1 |

The model has a floor: the largest indivisible class, `ContactSettingsMigrationTests` (14 tests), is
177.0 s in the unchanged profile and 202.0 s in the fast-hasher profile (the two were measured under different
machine load; the class does not hash). No amount of sharding by class goes below that.

## 12.5 Duration model

Audit-container figures are measured or derived from measured pairs. CI figures scale them by the observed
ratio between GitHub runs of the same 2,090 tests (1239–1899 s, median 1797 s) and the audit
serial mean (1958 s), i.e. ×0.63–×0.97, and add 53 s of job overhead. For parallel
rows the CI speed-up is assumed to lie between 2.5× and the 3.8× measured here, because hosted
vCPUs are shared and were not measured (L-16).

| Stage | What is in place | Audit container, test phase | Evidence | GitHub job, estimated |
|---|---|---|---|---|
| S0 | Today | 1958 s (32.6 min) | MEASURED (mean of 3) | 21–32 min (VERIFIED history) |
| S1 | + R-01 fast hasher (Phase 1) | 1403 s (23.4 min) | ESTIMATED = S0 × 0.716 (paired MEASURED ratio) | 16–24 min |
| S2 | + R-03 for `BatchTestCase` only, R-05b memoised bytes (what EXP-B/D changed) | 1397 s (23.3 min) | ESTIMATED = S1 − 6 s (MEASURED on `sitemcp`, EXP-A+B+D) | 16–23 min |
| S3 | + R-23 no inherited re-runs | 1330 s (22.2 min) | ESTIMATED = previous − 67 s (cost of the 98 executions in the fast-hasher profile, MEASURED) | 15–22 min |
| S4 | + R-04, R-06 remaining fixture work (Phase 2 complete) | 1180–1270 s (20–21 min) | ESTIMATED: 60–150 s of the 138 s still spent in `setUp` of `sitemcp.tests.test_unpublication` and the 203 s in class fixtures (both MEASURED with the fast hasher); how much of it can be shared is not measured | 13–21 min |
| P1 | S1 + `--parallel 4` (Phase 3) | 393 s (6.5 min) | **MEASURED** (EXP-A+I), speed-up 3.6× over S1 | 5–10 min |
| P2 | S4 + `--parallel 4` | 331–356 s (5.5–5.9 min) | ESTIMATED = S4 ÷ measured speed-up | 4–9 min |
| P3 | S4 + 4 shards × `--parallel 4` (Phase 5) | floor ≈177–202 s (largest class) + 16 s | ESTIMATED (model) | ≈4–5 min, bounded by the migration class |

Savings in successive rows are **not added from separate experiments**: S1 is a full-suite paired measurement,
S2 and S3 subtract costs measured *with the fast hasher already active*, and the parallel rows divide by a
speed-up measured on the complete suite.

## 12.6 Feasibility of 10, 5 and 3 minutes

"Duration" here means the whole pull-request test job on a GitHub-hosted runner, the number a person waits
for. Today it is 21–32 minutes.

| Target | Verdict | Basis |
|---|---|---|
| **10 minutes** | **Realistic after Phases 1 and 3.** | Fast hasher + `--parallel 4` ran the full suite in 393 s (6.5 min) in the audit container (MEASURED). Scaled to CI: 5–10 min including job overhead. The top of that range assumes a slow runner *and* a parallel speed-up of only 2.5×; it still meets the target. Needs confirmation on real runners (L-16) |
| **5 minutes** | **Plausible after Phase 2 as well, with little margin; not demonstrated.** | Requires S4 (≈1180–1270 s serial here) and a parallel speed-up near the measured one: 4–9 min estimated. On a slow runner it will miss. Sharding (P3) makes it robust, at the cost of a matrix. The single migration class of ≈177–202 s serial becomes the limiting unit |
| **3 minutes** | **Not achievable for the complete suite with the measures evaluated here.** | Job overhead (≈53 s) + database creation (≈15 s) + the largest indivisible class (≈177–202 s here; ≈110–195 s on CI runners) already exceed or equal 180 s. Reaching it would require splitting or redesigning `ContactSettingsMigrationTests` (14 tests that each migrate a populated schema both ways) and ≥ 6 shards — a change to protected data-loss tests for a gain nobody has asked for. A 3-minute *informational* signal is possible (for example one application's tests), but not as the gate |

**Realistic target to plan for: a pull-request gate of about 6–10 minutes after Phases 1 and 3 (estimated
range 5–10), with 5 minutes as a stretch goal after Phase 2 and, if wanted, sharding.** From 21–32 minutes that is a reduction of roughly
two thirds to three quarters, obtained without removing or weakening a single test.

## 12.7 Trade-offs of changing existing quality gates

| Possible change | Gain | What is given up | Position |
|---|---|---|---|
| Run a subset on pull requests and the full suite only before deployment | Shorter PR feedback | Failures found after merge, on `main`, by the person deploying; with one reviewer/merger this moves cost to the worst moment | **Not recommended** |
| Skip the deployment re-run when the tree hash already passed on the PR (Q-02) | ≈ one full run per deployment | Protection against a base-branch change between the PR run and the merge — none when hashes are identical, but the rule is easy to get subtly wrong | Defer; with a 6–10 minute gate the saving is small |
| `--parallel` in the gate | 3–4× | Serial-order coverage in the gate (a worker sees a different order). Mitigated by the weekly serial + shuffled run | Recommended after R-26 |
| Sharding | Robust 5 minutes | Simplicity: more YAML, a reconciliation job, more places for a module to be silently left out | Only if `--parallel` alone is not enough |
| Coverage and mutation checks on a schedule instead of per PR | Nothing lost today (they do not run at all) | — | Recommended |
| Making the Playwright job blocking immediately | Browser regressions stop merges | Flaky-browser risk blocks unrelated work | Informational first |
| `paths-ignore` for documentation | No run for docs-only PRs | If the test job is made a required check, a skipped job blocks the merge unless handled | Low priority; needs care |

## 12.8 What does not change

PostgreSQL 17 for every test; `TransactionTestCase` for threads, `on_commit` and migrations; real endpoints,
tokens, permissions and locks in protected tests; `makemigrations --check`; the order `test → build → deploy`;
Omar reviewing, merging and deploying.
