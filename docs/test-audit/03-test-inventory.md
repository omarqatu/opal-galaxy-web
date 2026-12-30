# 03 — Test inventory

The complete inventory is data, not prose: **`data/test-inventory.csv`** (and the same rows as
`data/test-inventory.json`) holds one row for each of the **2,090** tests discovered and executed at commit
`f6ad043d0689fee9da74cea8b01e01e81e7be346`. This document explains how to read it and summarises it. The same
rows are the *Test inventory* sheet of `Test-Suite-Engineering-Audit.xlsx`.

## 3.1 Reconciliation (VERIFIED)

| Source | Tests |
|---|---|
| Static AST inventory (`tools/static_inventory.py`: every `test*` method on every concrete `TestCase` subclass, inherited methods expanded) | 2,090 |
| Runtime discovery (`tools/audit_runner.py`, `AUDIT_LIST_ONLY=1`, the runner's own loader) | 2,090 |
| Executed in each of the three unchanged baseline runs (`Ran 2090 tests … OK`) | 2,090 |
| In one list but not the other | 0 |
| Skipped / expected failure / conditionally excluded | 0 / 0 / 0 |
| Latest CI runs on the same commit (#162, #163) | 2,090 |

## 3.2 Columns

The 55 fields required by the assignment are the first 55 columns, in the order requested. 26
supplementary columns follow (raw phase timings, counters and identifiers used by the other data files).

| # | Column | Source | Evidence label |
|---|---|---|---|
| 1 | Test ID | Assigned in discovery order, stable for this commit | VERIFIED |
| 2 | Fully qualified test identifier | Static inventory / runtime discovery | VERIFIED |
| 3 | Application | Static inventory / runtime discovery | VERIFIED |
| 4 | Module | Static inventory / runtime discovery | VERIFIED |
| 5 | File path | Static inventory / runtime discovery | VERIFIED |
| 6 | Source line | Static inventory / runtime discovery | VERIFIED |
| 7 | Test class | Static inventory / runtime discovery | VERIFIED |
| 8 | Test method | Static inventory / runtime discovery | VERIFIED |
| 9 | Parent test class | Static inventory / runtime discovery | VERIFIED |
| 10 | Test description | Docstring; else the comment above the test; else the method name as a sentence | VERIFIED |
| 11 | Business or functional objective | Functional-area rule on module and class (`tools/rubric.py`) | INFERRED |
| 12 | Technical objective | Purpose tags from names, assertions and calls | INFERRED |
| 13 | Scenario | Method name and class context | INFERRED |
| 14 | Preconditions | setUp / setUpTestData chain and class settings overrides | VERIFIED |
| 15 | Input data summary | Literal arguments and helper calls in the body | VERIFIED |
| 16 | Expected result | Assertion calls in the body | VERIFIED |
| 17 | Actual assertions | Assertion method names and counts (own + helper) | VERIFIED |
| 18 | Test category | Primary purpose by rubric priority order | INFERRED |
| 19 | Test level | Rubric in 01 §1.6 | INFERRED |
| 20 | Positive/negative/edge-case classification | Name and assertion patterns | INFERRED |
| 21 | Related application functionality | Static inventory / runtime discovery | VERIFIED |
| 22 | Related source files and symbols | coverage.py dynamic contexts of the test body | MEASURED |
| 23 | Related models and database tables | Tables named in the SQL the test executed | MEASURED |
| 24 | Related endpoints, views or MCP tools | Static inventory / runtime discovery | VERIFIED |
| 25 | Related permissions and security controls | Scopes, permissions and flags named in the source | VERIFIED |
| 26 | Shared fixtures | Classes whose setUpTestData/setUp run for the test | VERIFIED |
| 27 | Setup dependencies | Static inventory / runtime discovery | VERIFIED |
| 28 | External dependencies | Mocks in source; socket connects during the run | VERIFIED + MEASURED |
| 29 | Filesystem dependencies | Storage saves/deletes counted during the run | MEASURED |
| 30 | Database usage | TestCase kind and SQL statement count | MEASURED |
| 31 | Transaction requirements | TestCase kind and thread use | VERIFIED |
| 32 | Password hashing operations | PBKDF2 `encode` calls counted per phase | MEASURED |
| 33 | Media processing operations | Pillow saves and Wagtail renditions counted | MEASURED |
| 34 | Setup duration | Exclusive phase timing, run P1 | MEASURED |
| 35 | Test body duration | Exclusive phase timing, run P1 | MEASURED |
| 36 | Teardown duration | Exclusive phase timing, run P1 | MEASURED |
| 37 | Total duration | Sum of the test's phases (class fixture excluded) | MEASURED |
| 38 | Database query count | Cursor wrapper on every connection | MEASURED |
| 39 | Database query duration | Cursor wrapper | MEASURED |
| 40 | Execution frequency | Workflow triggers | VERIFIED |
| 41 | Business criticality | P0–P3 rubric — never derived from cost | INFERRED |
| 42 | Security criticality | Rubric | INFERRED |
| 43 | Regression protection value | Rubric (criticality, assertions, uniqueness) | INFERRED |
| 44 | Isolation status | Outcome in shuffled and reversed full runs | MEASURED |
| 45 | Parallel execution compatibility | Class-level reasons (10) | INFERRED + MEASURED |
| 46 | Flakiness indicators | Threads, sleeps, wall-clock values in source; outcomes across runs | VERIFIED |
| 47 | Related test IDs | Duplicate-group membership | VERIFIED |
| 48 | Duplication classification | 07 | VERIFIED / INFERRED |
| 49 | Optimization opportunity | Largest measured cost component of the test | MEASURED |
| 50 | Recommended engineering action | Rule on the above; default *Keep as is* | INFERRED |
| 51 | Modification risk | Criticality and kind | INFERRED |
| 52 | Estimated potential time saving | Hash time in the test's own phases × 0.93 (measured removal ratio, EXP-A) | ESTIMATED |
| 53 | Evidence reference | Run label and `file:line@commit` | VERIFIED |
| 54 | Confidence level | Per column family | — |
| 55 | Measurement status | Static inventory / runtime discovery | VERIFIED |

Honesty notes on the inferred columns: objective, scenario, expected result and the classification columns are
produced by documented rules from names, docstrings and assertion calls — they were not written by hand for
2,090 tests and they will be wrong for some rows. The measured columns come from one instrumented run (P1) that
was 3.3 % slower than the mean uninstrumented baseline; per-test durations vary by a median of 7.4 % between
runs (05 §5.7).

## 3.3 Summary by module (MEASURED, run P1)

| Module | Classes | Tests | TTC tests | Total s | Class fixture s | setUp s | Body s | Hashes | Hash s | SQL | P0 | P1 | P2 | P3 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `sitemcp.tests.test_unpublication` | 11 | 111 | 2 | 204.5 | 0.1 | 195.2 | 7.7 | 439 | 72.1 | 97587 | 111 | 0 | 0 | 0 |
| `core.tests` | 29 | 208 | 0 | 187.1 | 28.5 | 0.2 | 157.1 | 35 | 6.1 | 37463 | 20 | 79 | 94 | 15 |
| `core.test_contact_migrations` | 1 | 14 | 14 | 177.0 | 0.0 | 0.0 | 109.4 | 0 | 0.0 | 8357 | 14 | 0 | 0 | 0 |
| `core.test_album_admin` | 13 | 177 | 0 | 110.1 | 15.6 | 61.3 | 31.8 | 218 | 37.4 | 42340 | 90 | 87 | 0 | 0 |
| `core.test_albums` | 21 | 117 | 2 | 100.3 | 22.8 | 8.3 | 67.3 | 0 | 0.0 | 47376 | 17 | 100 | 0 | 0 |
| `sitemcp.tests.test_review_findings` | 14 | 103 | 18 | 79.3 | 0.1 | 66.7 | 6.1 | 382 | 63.6 | 7697 | 86 | 0 | 15 | 2 |
| `sitecontent.tests.test_final_concurrency` | 5 | 31 | 15 | 78.5 | 3.3 | 27.6 | 42.5 | 102 | 16.1 | 15818 | 31 | 0 | 0 | 0 |
| `sitemcp.tests.test_albums_acceptance` | 16 | 21 | 1 | 77.8 | 32.7 | 3.2 | 41.4 | 158 | 27.7 | 15430 | 6 | 15 | 0 | 0 |
| `sitemcp.tests.test_publication` | 11 | 84 | 1 | 73.8 | 0.1 | 60.9 | 12.1 | 344 | 59.4 | 9714 | 84 | 0 | 0 | 0 |
| `sitecontent.tests.test_expansion_concurrency` | 2 | 12 | 12 | 58.4 | 0.0 | 32.7 | 22.1 | 132 | 20.5 | 12671 | 12 | 0 | 0 | 0 |
| `sitemcp.tests.test_albums_compat` | 14 | 71 | 2 | 56.4 | 16.3 | 19.5 | 19.3 | 52 | 9.2 | 20990 | 31 | 40 | 0 | 0 |
| `core.test_visibility` | 6 | 50 | 7 | 47.4 | 3.6 | 0.1 | 35.9 | 29 | 5.0 | 4015 | 32 | 18 | 0 | 0 |
| `sitemcp.tests.test_mcp` | 7 | 62 | 0 | 44.5 | 0.1 | 42.4 | 1.9 | 254 | 41.6 | 2268 | 19 | 43 | 0 | 0 |
| `sitecontent.tests.test_expansion_hardening_concurrency` | 1 | 9 | 9 | 42.6 | 0.0 | 25.8 | 14.0 | 99 | 15.4 | 9803 | 9 | 0 | 0 | 0 |
| `sitemcp.tests.test_permissions` | 7 | 32 | 0 | 40.5 | 0.1 | 35.3 | 5.0 | 214 | 37.1 | 2415 | 32 | 0 | 0 | 0 |
| `sitecontent.tests.test_expansion` | 10 | 87 | 0 | 39.3 | 27.1 | 0.0 | 11.7 | 110 | 19.5 | 8078 | 19 | 68 | 0 | 0 |
| `core.test_indexing` | 5 | 21 | 0 | 37.9 | 5.5 | 0.0 | 32.2 | 5 | 0.8 | 14671 | 21 | 0 | 0 | 0 |
| `core.test_leads` | 12 | 63 | 4 | 34.1 | 6.6 | 0.0 | 21.7 | 3 | 0.6 | 5876 | 44 | 18 | 0 | 1 |
| `sitemcp.tests.test_oauth` | 8 | 63 | 0 | 33.7 | 0.1 | 31.9 | 1.5 | 178 | 31.0 | 2211 | 63 | 0 | 0 | 0 |
| `sitecontent.tests.test_migrations` | 2 | 8 | 8 | 33.6 | 0.0 | 0.6 | 23.1 | 0 | 0.0 | 1923 | 8 | 0 | 0 | 0 |
| `sitemcp.tests.test_albums_mcp` | 9 | 30 | 0 | 32.9 | 19.2 | 0.6 | 12.8 | 47 | 8.2 | 7114 | 14 | 16 | 0 | 0 |
| `sitemcp.tests.test_attachments` | 5 | 40 | 0 | 31.5 | 0.1 | 30.1 | 1.2 | 164 | 29.0 | 1658 | 14 | 26 | 0 | 0 |
| `sitemcp.tests.test_batches` | 6 | 46 | 0 | 31.3 | 0.1 | 27.1 | 4.0 | 170 | 28.1 | 2342 | 26 | 20 | 0 | 0 |
| `sitemcp.tests.test_migrations` | 2 | 8 | 8 | 30.8 | 0.0 | 0.4 | 18.4 | 0 | 0.0 | 1867 | 8 | 0 | 0 | 0 |
| `sitemcp.tests.test_albums_final_review` | 6 | 33 | 2 | 29.1 | 10.6 | 8.4 | 9.1 | 38 | 6.6 | 10442 | 17 | 16 | 0 | 0 |
| `sitecontent.tests.test_publication` | 10 | 64 | 0 | 27.1 | 16.7 | 0.0 | 10.1 | 61 | 10.4 | 7237 | 11 | 53 | 0 | 0 |
| `core.test_brand_video` | 8 | 59 | 0 | 26.2 | 7.3 | 8.0 | 10.5 | 7 | 1.2 | 10549 | 0 | 19 | 40 | 0 |
| `sitemcp.tests.test_album_publication` | 5 | 35 | 3 | 26.2 | 8.7 | 8.9 | 7.4 | 19 | 3.4 | 11002 | 9 | 26 | 0 | 0 |
| `catalog.tests.test_models` | 4 | 9 | 1 | 24.5 | 3.7 | 0.0 | 13.8 | 1 | 0.2 | 1683 | 2 | 7 | 0 | 0 |
| `core.test_analytics` | 3 | 17 | 0 | 22.7 | 2.6 | 0.0 | 19.9 | 2 | 0.3 | 3224 | 0 | 4 | 13 | 0 |
| `sitemcp.tests.test_albums_service` | 7 | 43 | 0 | 22.0 | 14.5 | 1.9 | 5.3 | 28 | 4.8 | 5212 | 5 | 38 | 0 | 0 |
| `sitecontent.tests.test_expansion_hardening` | 5 | 35 | 0 | 20.3 | 13.5 | 1.9 | 4.7 | 61 | 10.1 | 4844 | 18 | 17 | 0 | 0 |
| `sitecontent.tests.test_transactions` | 2 | 7 | 7 | 19.9 | 0.0 | 12.8 | 4.9 | 42 | 6.6 | 6444 | 7 | 0 | 0 | 0 |
| `sitecontent.tests.test_hardening` | 9 | 54 | 0 | 19.7 | 14.3 | 0.8 | 4.5 | 54 | 8.9 | 4112 | 6 | 48 | 0 | 0 |
| `core.test_contact` | 7 | 53 | 0 | 15.5 | 3.4 | 0.0 | 11.8 | 6 | 1.0 | 6535 | 12 | 41 | 0 | 0 |
| `sitecontent.tests.test_admin_concurrency` | 2 | 9 | 3 | 11.9 | 1.7 | 5.3 | 4.0 | 24 | 3.8 | 4067 | 9 | 0 | 0 | 0 |
| `core.test_contact_hours` | 8 | 41 | 0 | 11.7 | 7.7 | 0.0 | 3.6 | 0 | 0.0 | 1603 | 3 | 38 | 0 | 0 |
| `sitemcp.tests.test_ai_and_commands` | 4 | 27 | 0 | 11.4 | 0.1 | 10.9 | 0.4 | 60 | 10.4 | 736 | 4 | 23 | 0 | 0 |
| `sitecontent.tests.test_mcp` | 6 | 35 | 0 | 11.2 | 9.6 | 0.0 | 1.5 | 38 | 6.3 | 968 | 21 | 14 | 0 | 0 |
| `sitecontent.tests.test_expansion_acceptance` | 1 | 7 | 0 | 6.8 | 3.1 | 0.3 | 3.4 | 11 | 2.0 | 2449 | 4 | 3 | 0 | 0 |
| `sitemcp.tests.test_visibility_compat` | 5 | 19 | 0 | 6.7 | 3.1 | 3.0 | 0.6 | 19 | 3.0 | 498 | 4 | 15 | 0 | 0 |
| `sitecontent.tests.test_acceptance` | 1 | 25 | 0 | 6.6 | 1.6 | 1.0 | 3.9 | 6 | 1.0 | 3646 | 6 | 19 | 0 | 0 |
| `sitecontent.tests.test_expansion_performance` | 1 | 2 | 0 | 5.7 | 2.5 | 0.0 | 3.2 | 11 | 1.8 | 2090 | 0 | 0 | 0 | 2 |
| `sitecontent.tests.test_performance` | 1 | 3 | 0 | 4.8 | 1.5 | 0.0 | 3.3 | 6 | 1.0 | 2955 | 0 | 0 | 0 | 3 |
| `sitecontent.tests.test_expansion_multiagent` | 1 | 1 | 0 | 3.9 | 2.9 | 0.1 | 0.9 | 13 | 2.2 | 783 | 1 | 0 | 0 | 0 |
| `sitecontent.tests.test_formatting_audit` | 3 | 23 | 0 | 3.7 | 3.4 | 0.0 | 0.2 | 12 | 2.1 | 174 | 4 | 19 | 0 | 0 |
| `catalog.tests.test_import` | 1 | 21 | 0 | 2.1 | 1.0 | 0.0 | 0.9 | 0 | 0.0 | 576 | 1 | 20 | 0 | 0 |

"Total s" includes class fixtures; "TTC" = `TransactionTestCase`.

## 3.4 Distributions (2,090 tests)

**Test level** (INFERRED)

| Test level | Tests | Share | Test time s |
|---|---|---|---|
| Integration | 1173 | 56.1 % | 1377.6 |
| Component | 817 | 39.1 % | 266.5 |
| System | 77 | 3.7 % | 63.6 |
| Unit | 23 | 1.1 % | 0.0 |

**Primary category** (INFERRED; the first tag of the *Test category* column — a test may carry several)

| Primary category | Tests | Share | Test time s |
|---|---|---|---|
| Functional | 308 | 14.7 % | 168.9 |
| Validation | 290 | 13.9 % | 132.2 |
| Authorization | 239 | 11.4 % | 138.7 |
| Security | 238 | 11.4 % | 137.8 |
| Data integrity | 180 | 8.6 % | 80.1 |
| Error handling | 170 | 8.1 % | 117.1 |
| Authentication | 134 | 6.4 % | 103.3 |
| Concurrency | 114 | 5.5 % | 239.3 |
| Rendering | 89 | 4.3 % | 40.6 |
| Localization | 88 | 4.2 % | 55.2 |
| Migration | 58 | 2.8 % | 351.8 |
| Regression | 52 | 2.5 % | 24.1 |
| Compatibility | 48 | 2.3 % | 16.5 |
| Performance | 33 | 1.6 % | 57.2 |
| Database integrity | 28 | 1.3 % | 30.0 |
| Accessibility | 21 | 1.0 % | 15.1 |

**Polarity** (INFERRED)

| Polarity | Tests | Share | Test time s |
|---|---|---|---|
| Positive | 1014 | 48.5 % | 832.8 |
| Negative | 899 | 43.0 % | 664.1 |
| Edge case | 177 | 8.5 % | 210.8 |

**Business criticality** (INFERRED by rubric; never from cost)

| Business criticality | Tests | Share | Test time s |
|---|---|---|---|
| P0 | 955 | 45.7 % | 1196.0 |
| P1 | 950 | 45.5 % | 393.0 |
| P2 | 162 | 7.8 % | 103.0 |
| P3 | 23 | 1.1 % | 15.7 |

**Security criticality** (INFERRED)

| Security criticality | Tests | Share | Test time s |
|---|---|---|---|
| Low | 947 | 45.3 % | 537.6 |
| Medium | 504 | 24.1 % | 703.9 |
| Critical | 454 | 21.7 % | 307.0 |
| High | 185 | 8.9 % | 159.3 |

**Regression protection value** (INFERRED)

| Regression protection value | Tests | Share | Test time s |
|---|---|---|---|
| High | 1797 | 86.0 % | 1556.7 |
| Medium | 288 | 13.8 % | 150.2 |
| Low | 5 | 0.2 % | 0.9 |

**Recommended engineering action** (INFERRED; no test is recommended for removal)

| Recommended engineering action | Tests | Share | Test time s |
|---|---|---|---|
| Keep as is | 966 | 46.2 % | 196.1 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData | 417 | 20.0 % | 315.1 |
| R-05 reuse immutable image bytes / in-memory media storage | 168 | 8.0 % | 204.8 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-04 move immutable setUp rows to setUpTestData | 138 | 6.6 % | 202.6 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-05 reuse immutable image bytes / in-memory media storage | 105 | 5.0 % | 77.8 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-04 move immutable setUp rows to setUpTestData; R-05 reuse immutable image bytes / in-memory media storage | 71 | 3.4 % | 62.3 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-04 move immutable setUp rows to setUpTestData; R-08 keep; run in a serial or dedicated shard | 43 | 2.1 % | 191.9 |
| R-08 keep; run in a serial or dedicated shard | 42 | 2.0 % | 321.6 |
| R-01 test-only fast password hasher | 41 | 2.0 % | 17.1 |
| R-01 test-only fast password hasher; R-05 reuse immutable image bytes / in-memory media storage | 25 | 1.2 % | 50.6 |
| R-04 move immutable setUp rows to setUpTestData | 24 | 1.1 % | 8.0 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-08 keep; run in a serial or dedicated shard | 12 | 0.6 % | 9.3 |
| R-01 test-only fast password hasher; R-04 move immutable setUp rows to setUpTestData | 11 | 0.5 % | 6.7 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-04 move immutable setUp rows to setUpTestData; R-07 review whether TransactionTestCase is required | 9 | 0.4 % | 26.0 |
| R-04 move immutable setUp rows to setUpTestData; R-05 reuse immutable image bytes / in-memory media storage | 5 | 0.2 % | 3.1 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-07 review whether TransactionTestCase is required | 5 | 0.2 % | 3.6 |
| R-01 test-only fast password hasher; R-03 create accounts once in setUpTestData; R-08 keep; run in a serial or dedicated shard; R-05 reuse immutable image bytes / in-memory media storage | 4 | 0.2 % | 3.8 |
| R-01 test-only fast password hasher; R-08 keep; run in a serial or dedicated shard | 2 | 0.1 % | 1.9 |
| R-04 move immutable setUp rows to setUpTestData; R-07 review whether TransactionTestCase is required | 2 | 0.1 % | 5.2 |

**Functional area** (INFERRED from module and class)

| Functional area | Tests | Share | Test time s |
|---|---|---|---|
| F19 Content MCP (proposals, audits, bulk publication, restoration) | 251 | 12.0 % | 131.4 |
| F18 Album management over MCP (service, tools, publication, compatibility) | 233 | 11.1 % | 142.4 |
| F15 Gallery publication (browser review page and MCP two-step publication) | 187 | 8.9 % | 152.8 |
| F09 Album editor in the Wagtail admin and the two gallery roles | 177 | 8.5 % | 94.6 |
| F20 Content MCP catalogue expansion (new brand x category rows) | 153 | 7.3 % | 128.0 |
| F01 Public website pages, navigation and design system | 143 | 6.8 % | 52.7 |
| F08 Gallery albums: models, rules, public album pages | 115 | 5.5 % | 63.6 |
| F07 Gallery visibility rule and published-image immutability | 114 | 5.5 % | 111.5 |
| F16 Gallery unpublication and published-gallery browsing over MCP | 111 | 5.3 % | 204.3 |
| F04 Contact settings, working hours, WhatsApp/call click log | 91 | 4.4 % | 14.8 |
| F11 Photo batch upload pipeline, privacy confirmation, AI metadata, retention | 73 | 3.5 % | 42.6 |
| F13 OAuth 2.1 authorization server (discovery, registration, PKCE, tokens) | 63 | 3.0 % | 33.6 |
| F03 Quote form and lead capture (validation, spam rules, Turnstile, n8n webhook) | 62 | 3.0 % | 15.0 |
| F12 MCP endpoint transport and gallery tools | 62 | 3.0 % | 44.5 |
| F06 Home-page brand video (rendering, editor switch, delivery endpoint) | 59 | 2.8 % | 18.9 |
| F21 Schema and data migrations on populated databases | 54 | 2.6 % | 329.5 |
| F17 MCP direct attachment upload (experimental) | 40 | 1.9 % | 31.4 |
| F10 Catalogue models, drafts and catalogue import | 32 | 1.5 % | 3.3 |
| F14 MCP permissions and role boundaries for ordinary accounts | 32 | 1.5 % | 40.4 |
| F02 Search-engine indexing control (INDEXABLE_HOSTS, robots, canonical) | 21 | 1.0 % | 32.4 |
| F05 Analytics tags (GA4, Cloudflare) and their privacy limits | 17 | 0.8 % | 20.1 |

## 3.5 Companion files

| File | Rows | Content |
|---|---|---|
| `data/test-inventory.csv` / `.json` | 2,090 | The inventory |
| `data/test-class-summary.csv` | 317 | One row per test class: fixture cost, phase sums, hashes, SQL, base classes |
| `data/module-summary.csv` | 47 | One row per test module |
| `data/test-dependencies.csv` | 10,499 | Edge list: test → class, base, fixture, helper, setting, MCP tool, duplicate group |
| `data/test-traceability.csv` | 2,090 | Business function → module → source files → tables → permissions → endpoints/tools → test |
| `data/performance-results.csv` | — | Per-test phase timings and counters for every profiled run |
| `data/protected-tests.csv` | 1,324 | Protected-test register (09) |
