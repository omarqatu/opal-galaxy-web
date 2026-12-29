# 02 — Current test architecture

Audited commit `f6ad043d0689fee9da74cea8b01e01e81e7be346`. Counts are VERIFIED (static AST inventory reconciled
with runtime discovery); timings are MEASURED in profile run P1 on PostgreSQL 17.12 unless stated otherwise.

## 2.1 Shape of the suite

| Measure | Value | Evidence |
|---|---|---|
| Test framework | Django `unittest` runner only (`python manage.py test --noinput`); no pytest configuration | VERIFIED |
| Test files | 47 modules in 4 applications, 29,160 lines of test code | VERIFIED |
| Test classes | 333 defined: 317 that contribute tests, 16 abstract bases | VERIFIED |
| Tests | 2,090 executed = 2,090 statically discovered (0 difference) | VERIFIED |
| Inherited executions | 98 tests run again through a subclass (57 distinct methods re-executed, see 07) | VERIFIED |
| Skips / expected failures / conditional tests | 0 / 0 / 0 | VERIFIED |
| `django.test.TestCase` | 1,948 tests in 285 classes — 67.0 % of test time | MEASURED |
| `TransactionTestCase` | 119 tests in 28 classes — **5.7 % of tests, 33.0 % of test time** | MEASURED |
| `SimpleTestCase` | 23 tests in 4 classes — 0.016 s in total | MEASURED |
| Non-Django test asset | `tests/browser/homepage_dialogs.js` (Playwright) with `fixture.py`; documented in `tests/browser/README.md`; **not executed by CI** | VERIFIED |

```mermaid
flowchart TB
  subgraph Runner["python manage.py test --noinput (django DiscoverRunner, serial, one process)"]
    direction TB
    D["Discovery: 47 test modules, 4 apps<br/>317 test classes + 16 abstract bases, 2,090 tests"]
    DB[(test_opal on PostgreSQL 17<br/>created by full migrate each run)]
    D --> G1 & G2 & G3
    G1["django.test.TestCase<br/>1,948 tests<br/>class atomic + per-test savepoint"]
    G2["SimpleTestCase<br/>23 tests, no database"]
    G3["TransactionTestCase (run last)<br/>119 tests: 39 migration, 64 threaded, 16 commit/autocommit<br/>TRUNCATE flush after every test"]
    G1 --> DB
    G3 --> DB
  end
  subgraph Apps["Test code by application"]
    C[core: 820 tests / 11 modules<br/>site, leads, albums, visibility, contact]
    M[sitemcp: 828 tests / 17 modules<br/>OAuth, MCP tools, batches, publication]
    S[sitecontent: 412 tests / 17 modules<br/>Content MCP, catalogue expansion]
    K[catalog: 30 tests / 2 modules]
  end
  Apps --> D
  FS[/"DATA_DIR on disk<br/>media/, private/batches/<br/>never cleaned"/]
  G1 --> FS
  G3 --> FS
  B["tests/browser/homepage_dialogs.js<br/>Playwright, 1 script<br/>NOT run by CI"]:::off
  classDef off fill:#fff3cd,stroke:#c9a227
```

### By application

| Application | Modules | Tests | Share of tests | Test time (s) | Share of time |
|---|---|---|---|---|---|
| `sitemcp` | 17 | 828 | 39.6 % | 726.5 | 42.5 % |
| `core` | 11 | 820 | 39.2 % | 666.4 | 39.0 % |
| `sitecontent` | 17 | 412 | 19.7 % | 293.0 | 17.2 % |
| `catalog` | 2 | 30 | 1.4 % | 21.8 | 1.3 % |

Test time here is the sum of per-test phases (1,707.7 s); class-level fixtures add 315.3 s on top and are
reported per class in `data/test-class-summary.csv`.

### By test level (INFERRED by the rubric in 01 §1.6)

| Level | Tests | Share | Time (s) | Share of time |
|---|---|---|---|---|
| Unit (no database, no client) | 23 | 1.1 % | 0.02 | 0.0 % |
| Component (ORM/service/command against PostgreSQL) | 817 | 39.1 % | 266.5 | 15.6 % |
| Integration (HTTP client or JSON-RPC through the URL stack) | 1,173 | 56.1 % | 1,377.6 | 80.7 % |
| System (multi-step business scenario through real consent and token exchange) | 77 | 3.7 % | 63.6 | 3.7 % |
| End-to-end in a browser | 0 in CI (1 Playwright script outside CI) | — | — | — |

**FND-05 — The pyramid is inverted towards integration (VERIFIED counts, INFERRED levels).** 95 % of tests need
the database and 56 % go through the full request stack; only 23 tests (1.1 %) run without PostgreSQL. This is
a deliberate and defensible choice for this product — the rules being protected (visibility, permissions,
publication) live in queries, middleware and transactions — but it means almost every test pays for fixtures,
and fixture cost is therefore the dominant lever (see 05).

## 2.2 Base classes and what they cost

Sixteen abstract bases carry almost all shared setup. Fan-out is VERIFIED from the class hierarchy; cost is
MEASURED.

| Base class | File | Tests / classes inheriting | What it builds | Where | Measured cost |
|---|---|---|---|---|---|
| `BatchTestCase` | `sitemcp/tests/test_batches.py` | 512 / 63 | 3 users (PBKDF2 each), group, permissions, a photo batch | `setUp` — **once per test** | ≈0.5 s of hashing per test; the root of FND-01 |
| `McpTestCase` | `sitemcp/tests/test_mcp.py` | 326 / 39 | adds an OAuth client and access token | `setUp` | 43.0 s own time over 63 direct tests |
| `UnpublicationTestCase` | `sitemcp/tests/test_unpublication.py` | 109 / 10 | adds published photographs and a fourth user | `setUp` | **194.6 s** — 1.79 s per test, 436 hashes, 92 k SQL statements |
| `PublicationTestCase` | `sitemcp/tests/test_publication.py` | 83 / 9 | adds described batch items | `setUp` | 57.8 s |
| `RoleTestCase` | `sitemcp/tests/test_permissions.py` | 32 / 6 | ordinary (non-superuser) accounts per role | `setUp` | 30.7 s |
| `AlbumsTestCase` | `sitemcp/tests/albums_base.py` | 156 / 40 | `seed_site` + `gallery_permissions` + 4 users | `setUpTestData` — once per class | **85.5 s** for 40 builds (2.14 s each) |
| `core.test_albums.AlbumTestCase` | `core/test_albums.py` | 291 / 32 | seeded site + gallery page + photographs | `setUpTestData` + `setUp` | 38.3 s class fixtures + per-test setUp |
| `ContentTestCase` | `sitecontent/tests/base.py` | 342 / 48 | `Fixture.build`: pages, catalogue, 6 users, 2 OAuth clients | `setUpTestData` | 50.5 s for 31 builds; rebuilt **per test** in TransactionTestCase users |
| `ExpansionTestCase` | `sitecontent/tests/expansion_base.py` | 130 / 17 | adds expansion flag and brand × category rows | `setUpTestData` | 27.1 s for 10 builds |

```mermaid
flowchart LR
  BT["BatchTestCase.setUp<br/>3× create_user + group + perms + batch<br/>per TEST · 512 tests / 63 classes"]:::hot
  MT["McpTestCase.setUp<br/>+ OAuth client/token · 326 tests"]:::hot
  PT[PublicationTestCase · 83]
  UT[UnpublicationTestCase · 109]
  RT[RoleTestCase · 32]
  AT[AttachmentTestCase · 36]
  BT --> MT --> PT & UT & RT & AT
  BT --> RF[test_review_findings · 103]
  BT --> OA[test_oauth · 63]
  BT --> AI[test_ai_and_commands · 27]

  SEED[["seed_site command<br/>seed/opal.json + 20 images"]]:::fx
  ABT["AlbumsTestCase.setUpTestData<br/>seed_site + gallery_permissions + 4 users<br/>per CLASS · 156 tests / 40 classes"]:::fx
  AMT["AlbumMcpTestCase.setUp · 66"]
  SC["Scenario (acceptance) · 43 tests / 18 classes"]
  SEED --> ABT --> AMT --> SC
  ALB["core.test_albums.AlbumTestCase<br/>setUpTestData + setUp · 291 tests / 32 classes"]:::fx
  SEED --> ALB --> ADM[core.test_album_admin · 177]

  FX[["sitecontent Fixture.build<br/>pages + catalogue + 6 users + 2 OAuth clients"]]:::fx
  CT["ContentTestCase.setUpTestData<br/>per CLASS · 342 tests / 48 classes"]:::fx
  ET["ExpansionTestCase · 130 tests / 17 classes"]
  FX --> CT --> ET --> HB[HardeningBase · 35]
  FX --> TX["TransactionTestCase users of Fixture.build<br/>rebuilt per TEST after each flush"]:::hot
  classDef hot fill:#f8d7da,stroke:#b5483a
  classDef fx fill:#e7ecf5,stroke:#1f2a44
```

**FND-03 — Immutable accounts are created in `setUp` instead of `setUpTestData` (VERIFIED + MEASURED).**
Users are created in `setUp` for 713 tests and in `setUpTestData` for 294. The `setUp` phase costs 731.8 s
(36 % of the run), of which 467.9 s is password hashing for accounts that no test modifies in a way a
savepoint rollback would not undo.

**FND-04 — Class fixtures are rebuilt for many small classes (MEASURED).** `setUpTestData` runs 186 times at
more than one second each and costs 311.8 s. 28 classes hold exactly one test and cost 123.2 s between them;
the acceptance module (`test_albums_acceptance`) pays 32.7 s of class fixtures for 21 tests because each
business scenario is its own class.

## 2.3 Database lifecycle

```mermaid
sequenceDiagram
  participant R as DiscoverRunner
  participant PG as PostgreSQL 17 (test_opal)
  participant TC as TestCase class
  participant TT as TransactionTestCase
  R->>PG: CREATE DATABASE + run every migration (once per run, no --keepdb)
  loop each TestCase class (1,948 tests in 285 classes)
    R->>TC: setUpClass → BEGIN (class atomic)
    TC->>PG: setUpTestData() rows (once per class)
    loop each test
      TC->>PG: SAVEPOINT
      TC->>PG: setUp() rows (once per TEST — users are hashed here)
      TC->>PG: test body
      TC->>PG: ROLLBACK TO SAVEPOINT
    end
    R->>PG: ROLLBACK (class atomic)
  end
  loop each TransactionTestCase test (119)
    TT->>PG: setUp(): rebuild what the last flush removed (roots, seed, users)
    TT->>PG: test body in autocommit, extra connections per thread
    TT->>PG: TRUNCATE all tables + post_migrate (flush)
  end
  R->>PG: DROP DATABASE
```

| Step | Measured cost | Note |
|---|---|---|
| Create `test_opal` and run every migration | 13.8–15.8 s per run | No `--keepdb` in CI; 0.7 % of the run |
| `TestCase` class atomic + per-test savepoint | 21,298 `SAVEPOINT` + 21,298 `RELEASE` = 12.9 s | Cheap; the correct default |
| `TransactionTestCase` flush | 119 `TRUNCATE` statements, 15.4 s (130 ms each) inside 50.1 s of `_post_teardown` | Each flush also removes the Wagtail root page, locale and default site |
| Rebuild after flush | folded into `setUp` of the 119 tests | `seed_site` or `Fixture.build` re-run per test |
| Drop database | 0.5–0.7 s | |

**FND-06 — `TransactionTestCase` is used where it is needed, and it is expensive (VERIFIED + MEASURED).**
The 119 tests split into 39 migration tests (they drive `MigrationExecutor` backwards and forwards on a
populated schema), 64 that start real threads to contend for row locks (MEASURED), and 16 that assert
autocommit, `on_commit` or second-connection behaviour without starting a thread. A source review found the use justified in nearly every class; no class is an obvious candidate to become a `TestCase`, and each should be re-checked individually before any change (R-07).
The cost is structural — every one of them rebuilds the site after the previous flush — which is
why they are 33 % of test time.

## 2.4 Settings behaviour under test

`opal/settings.py` branches on `"test" in sys.argv` for exactly two things (VERIFIED): the static-files storage
backend and `TURNSTILE_BYPASS`. It does **not** set `PASSWORD_HASHERS`, a test `MEDIA_ROOT`, or a test email
backend:

* Passwords in tests are hashed with production PBKDF2-SHA256 at 1,000,000 iterations — measured mean
  168.5 ms per hash, 3,654 hashes per run (FND-01, see 05).
* `MEDIA_ROOT` and the private batch directory live under `DATA_DIR` (here `/tmp/data`), on disk, shared by
  every test and **never cleaned** (FND-10): one run leaves ≈12,000 files / ≈499 MB behind.
* Class-level `@override_settings` is used on 201 of the 317 classes for a small, consistent vocabulary:
  `SITE_BASE_URL` (82 classes), `ALLOWED_HOSTS` (80), and feature-flag bundles (`**ON`, `**ALL_ON`,
  `**CONTENT_ON`, `**EXPANSION_ON`, `**ALBUMS_ON`). No test mutates `settings` without an override context.

## 2.5 External boundaries

| Boundary | How tests handle it | Evidence |
|---|---|---|
| Outbound HTTP (n8n webhook, attachment fetch, Turnstile, AI provider) | Mocked with `unittest.mock.patch` in 112 tests (`requests.get` 35, `socket.getaddrinfo` 34, `core.leads.requests.post` 17, …) | VERIFIED |
| Real network | **0 outbound connections** during the full run (socket connect instrumented) | MEASURED |
| Filesystem | 840 tests write through `FileSystemStorage` (11,334 saves in the run); 5 tests spawn a subprocess to import settings with a changed environment | MEASURED |
| Clock | 54 tests depend on wall-clock values; 2 call `sleep`; none failed under shuffle or reverse order | VERIFIED / MEASURED |
| Threads | **FND-12.** 120 tests start threads (1,365 starts): 64 `TransactionTestCase` tests race real threads on their own PostgreSQL connections on purpose; 56 gallery-rendering `TestCase` tests start them through library code while renditions are generated | MEASURED |

## 2.6 Conventions observed (VERIFIED)

* Test names are full English sentences (`test_a_cancelled_batch_never_publishes_under_concurrency`); 349
  tests add a docstring and many classes carry a comment explaining the rule being protected.
* Files named after review rounds (`test_review_findings`, `test_albums_final_review`,
  `test_expansion_hardening`, `test_final_concurrency`) record *why* a test exists — each maps to a numbered
  finding of an earlier security or correctness review. They are regression tests and are treated as protected
  (09).
* 81 tests use `subTest`; 5 use `assertNumQueries`; 5 "performance" tests assert query-count ceilings rather
  than wall time, which is the stable way to do it.
* There is no shared `conftest`-style module: helpers (`photo_bytes`, `rpc`, `call_tool`, `make_user`) are
  imported from the base modules listed above.

## 2.7 Assessment

| Aspect | Assessment | Finding |
|---|---|---|
| Behavioural coverage of security rules | Strong: 899 negative-path and 177 edge-case tests; 91 % statement / 85 % branch coverage (08) | — |
| Isolation | Strong: every test passed in default, shuffled and reversed order (10) | — |
| Determinism | Strong: 0 flaky outcomes across 7 complete runs; no network | — |
| Fixture economy | Weak: 52 % of run time is setup (`setUp` 731.8 s + `setUpTestData` 311.8 s) | FND-01, FND-03, FND-04 |
| Test-only configuration | Missing: no fast hasher, no isolated media root | FND-01, FND-10 |
| Level balance | Integration-heavy; 23 unit tests | FND-05 |
| Browser behaviour | One Playwright script exists but is not wired into CI | FND-07 |
| Execution model | Single process, serial, one job | FND-13 (10) |
