# 05 — Performance baseline and profiling

All numbers are MEASURED on commit `f6ad043d0689fee9da74cea8b01e01e81e7be346`, PostgreSQL 17.12
(`postgres:17-alpine`, image defaults), Python 3.13.18, Django 5.2.20, in the audit container (4 cores, no
other load during the baselines). Tools: `tools/timed_run.py`, `tools/audit_runner.py`, `tools/cpu_sampler.py`,
`tools/analyze.py`. Raw per-test data: `data/performance-results.csv`; summary: `data/performance-summary.json`.

## 5.1 Unchanged baseline — three complete runs

Command, exactly as CI runs it, plus `--timing`: `python manage.py test --noinput --timing`. No instrumentation,
no settings change, serial, fresh database each run.

| Run | Started (UTC) | Tests | Result | Test phase reported by unittest (s) | Wall clock of the command (s) | DB create + migrate (s) | DB drop (s) | CPU / wall | Peak RSS (MB) |
|---|---|---|---|---|---|---|---|---|---|
| base1 | 21:24:50 | 2090 | OK | 1947.289 | 1964.6 | 14.5 | 0.66 | 0.77 | 477 |
| base2 | 21:57:39 | 2090 | OK | 1931.227 | 1947.5 | 13.8 | 0.59 | 0.77 | 479 |
| base3 | 22:30:06 | 2090 | OK | 1995.341 | 2012.5 | 14.8 | 0.61 | 0.76 | 477 |

| Statistic (test phase) | Value |
|---|---|
| Mean | **1958.0 s (32 min 38 s)** |
| Minimum / maximum | 1931.2 s / 1995.3 s |
| Standard deviation | 27.2 s |
| Coefficient of variation | 1.39 % |
| Spread (max − min) / mean | 3.27 % |

![baselines.png](charts/baselines.png)

For comparison, the six CI runs of the same 2,090 tests took 1,239–1,899 s (06): the audit container sits at the
slow end of the range GitHub's runners produced, and is far steadier (CV 1.4 % here against 1.05×–1.43×
swings in CI for identical commits).

**Resource profile during the baselines (sampled every 10 s from `/proc`):** the test process used 75–76 % of
one core; all PostgreSQL backends together 4 %; the Docker port proxy ≈6 %; 1-minute load never exceeded
1.41 on 4 cores; available memory never fell below 14.9 GB; block reads were negligible after the first run
(40–56 blocks). **FND-02 — The suite is CPU-bound in the single Python test process (MEASURED).** It is not
waiting on disk, memory, network or the database server; three of four cores are idle throughout.

## 5.2 Where the time goes — phase separation

Run P1 is the same command with `--testrunner=audit_runner.AuditRunner`, which times every phase exclusively
(time spent in a nested phase is not counted in its parent). P1 ran concurrently with three other audit runs
and took 2023.1 s for the test phase, 3.3 % above the baseline mean. That difference is machine load, not the instrumentation: measured alone on
84 tests in three alternating pairs, the instrumented runner took 64.21 s against 64.20 s plain (11, EXP-OVH).

| Phase | Seconds | Share of test phase | What happens there |
|---|---|---|---|
| Test discovery | 0.14 | 0.0 % | Import 47 modules |
| Create database + all migrations | 15.8 | (outside) | `CREATE DATABASE`, every migration, `post_migrate` |
| System checks | 0.13 | (outside) | |
| `setUpClass` own work | 3.0 | 0.1 % | Class atomic, class-level `override_settings` |
| **`setUpTestData`** | **311.8** | **15.4 %** | Class fixtures: `seed_site`, `Fixture.build`, users (572 hashes) |
| Django per-test pre-setup | 1.2 | 0.1 % | Savepoint, client, mail outbox |
| **`setUp`** | **731.8** | **36.2 %** | Per-test fixtures (2,797 hashes = 467.9 s) |
| **Test bodies** | **828.2** | **40.9 %** | The behaviour under test |
| `tearDown` | 10.8 | 0.5 % | |
| `addCleanup` callbacks | 85.6 | 4.2 % | Almost entirely migration tests migrating the schema back to the newest state |
| Django per-test post-teardown | 50.1 | 2.5 % | Savepoint rollback; for `TransactionTestCase`, the `TRUNCATE` flush (119 × 130 ms) |
| `tearDownClass` | 0.5 | 0.0 % | |
| Runner time between tests | 0.1 | 0.0 % | |
| **Test phase total** | **2023.1** | 100 % | Unexplained remainder: 0.0 s |
| Drop database | 0.5 | (outside) | |

![phase-totals.png](charts/phase-totals.png)

**FND-03 restated with numbers.** Fixture construction (`setUp` + `setUpTestData`) is
1043.6 s = **51.6 %** of the test phase; test bodies
are 40.9 %. More than half of every CI run prepares data rather than checks behaviour.

## 5.3 Bottleneck attribution

Sub-measurements are taken inside the phases above by wrapping the hasher, the database cursor, Pillow's
`Image.save`, Wagtail's rendition creation, storage saves, `Thread.start` and `socket.connect`.

| Cost centre | Count | Seconds | Share of test phase | Evidence |
|---|---|---|---|---|
| **Password hashing (PBKDF2-SHA256, 1,000,000 iterations)** | 3,654 | **615.5** | **30.4 %** | MEASURED; mean 168.5 ms per hash |
| SQL round trips (statement send → result) | 614,356 | 521.1 | 25.8 % | MEASURED; mean 0.848 ms; includes client-side psycopg time and lock waits |
| Wagtail renditions (resize + encode + save) | 3,201 | 86.5 | 4.3 % | MEASURED |
| Pillow image encodes (incl. those inside renditions) | 7,091 | 69.3 | 3.4 % | MEASURED; overlaps renditions |
| Storage saves to disk | 11,334 | 1.9 | 0.1 % | MEASURED — disk I/O is not a bottleneck |
| Media upper bound (renditions + encodes + saves, overlap ignored) | | | ≤ 7.8 % | MEASURED |
| Outbound network | 0 connects | 0 | 0 % | MEASURED |
| Thread starts | 1,365 | (inside bodies) | — | MEASURED count; waits not separated |
| Remaining Python and framework time (ORM object construction, template rendering, request/response cycle, Wagtail page tree, migrations' Python) | | ≥ 728.7 | ≥ 36.0 % | By subtraction |

![attribution.png](charts/attribution.png)

### FND-01 — One third of the run is production-strength password hashing (MEASURED, confirmed by experiment)

* `opal/settings.py` does not override `PASSWORD_HASHERS`, so `create_user`, `set_password` and
  `client.login` in tests use Django 5.2's default PBKDF2 at 1,000,000 iterations.
* 3,654 hashes: 2,797 in `setUp` (467.9 s), 572 in `setUpTestData`
  (98.5 s), 285 in test bodies (49.2 s — logins and password checks).
* `BatchTestCase.setUp` alone creates three users for each of 512 tests.
* EXP-A (11) replaced the hasher in an out-of-tree settings module and re-ran everything: 2,090 tests passed
  and the test phase fell from 2,023.1 s to 1,449.5 s (**−573.6 s, −28.4 %**) in a paired concurrent run. The
  measured saving is 93 % of the measured hashing time, which validates the attribution.

### SQL in detail

| Verb | Statements | Seconds |
|---|---|---|
| `SELECT` | 390,490 | 345.8 |
| `INSERT` | 108,449 | 75.6 |
| `UPDATE` | 50,209 | 39.1 |
| `TRUNCATE` | 119 | 15.4 |
| `SET` | 4,144 | 9.4 |
| `ALTER` | 5,982 | 7.3 |
| `SAVEPOINT` | 21,298 | 6.7 |
| `RELEASE` | 21,298 | 6.3 |
| `SELECT` | 1,283 | 4.5 |
| `DELETE` | 5,403 | 3.6 |

47,477 distinct statement shapes. 294 statements per test on average. The most expensive shapes:

| Statement shape (truncated) | Executions | Total s | Mean ms |
|---|---|---|---|
| `SELECT wagtailcore_page.id, wagtailcore_page.path, wagtailcore_page.depth, wagtailcore_page.numchild, wagtailc…` | 50030 | 54.791 | 1.095 |
| `SELECT sitecontent_contentbatch.id, sitecontent_contentbatch.uuid, sitecontent_contentbatch.reference, sitecon…` | 2244 | 45.845 | 20.43 |
| `SELECT catalog_productcategory.id, catalog_productcategory.latest_revision_id, catalog_productcategory.live, c…` | 10387 | 20.13 | 1.938 |
| `TRUNCATE wagtailcore_groupapprovaltask_groups, sitecontent_contentchange, sitecontent_contentchange_sources, w…` | 119 | 15.447 | 129.806 |
| `SELECT auth_permission.id, auth_permission.name, auth_permission.content_type_id, auth_permission.codename FRO…` | 15059 | 11.124 | 0.739 |
| `SELECT wagtailimages_image.id, wagtailimages_image.collection_id, wagtailimages_image.title, wagtailimages_ima…` | 14584 | 9.737 | 0.668 |
| `SET CONSTRAINTS ALL IMMEDIATE…` | 1951 | 8.369 | 4.29 |
| `SELECT %s AS a FROM wagtailcore_site INNER JOIN wagtailcore_page ON (wagtailcore_site.root_page_id = wagtailco…` | 10998 | 7.963 | 0.724 |
| `SELECT %s AS a FROM django_content_type WHERE django_content_type.id = %s LIMIT 1…` | 16044 | 7.949 | 0.495 |
| `SELECT sitecontent_technicalsource.id, sitecontent_technicalsource.uuid, sitecontent_technicalsource.reference…` | 686 | 6.624 | 9.656 |
| `INSERT INTO wagtailimages_image (collection_id, title, file, description, width, height, created_at, uploaded_…` | 8152 | 6.323 | 0.776 |
| `SELECT wagtailcore_collection.id, wagtailcore_collection.path, wagtailcore_collection.depth, wagtailcore_colle…` | 11467 | 6.273 | 0.547 |

Three observations (MEASURED): (1) the Wagtail page-tree `SELECT` runs 50,030 times — it is the framework
resolving site root and page routes on every request and is not a test defect; (2) the `sitecontent_contentbatch`
select averages 20 ms — INFERRED to be the `select_for_update()` on `ContentBatch` (`sitecontent/proposals.py`,
`operations.py`, `expansion.py`) waiting on a row lock in the concurrency tests, which is the behaviour those tests exist to prove; (3) `TRUNCATE` is the single slowest statement at 130 ms, executed once per
`TransactionTestCase` test. **FND-14:** there is no evidence of a pathological query; SQL cost is the sum of a
very large number of sub-millisecond round trips, most of them issued while building fixtures
(339,836 of 614,356 statements, 55 %, are issued in `setUp` and `setUpTestData`).

## 5.4 Distribution of test durations

| Statistic (per test, own phases) | Seconds |
|---|---|
| Mean | 0.817 |
| Median | 0.385 |
| 90th percentile | 1.87 |
| 95th percentile | 3.14 |
| 99th percentile | 8.08 |
| Maximum | 18.69 |

| Duration bucket | Tests | Seconds in bucket | Share of test time |
|---|---|---|---|
| 0–0.05 s | 360 | 5.7 | 0.3 % |
| 0.05–0.1 s | 158 | 11.8 | 0.7 % |
| 0.1–0.25 s | 335 | 56.5 | 3.3 % |
| 0.25–0.5 s | 321 | 116.8 | 6.8 % |
| 0.5–1 s | 533 | 389.2 | 22.8 % |
| 1–2 s | 226 | 352.6 | 20.6 % |
| 2–5 s | 98 | 286.9 | 16.8 % |
| 5–10 s | 41 | 253.3 | 14.8 % |
| 10–∞ s | 18 | 234.8 | 13.8 % |

![histogram.png](charts/histogram.png)

### Pareto

| Share of per-test time | Tests needed | Share of tests |
|---|---|---|
| 50 % | 198 | 9.5 % |
| 80 % | 681 | 32.6 % |
| 90 % | 958 | 45.8 % |
| Top 100 tests | 100 | 37.3 % of per-test time |

![pareto.png](charts/pareto.png)

**FND-15 (MEASURED).** Time is concentrated but not in a handful of outliers: the 59 tests above 5 s are 28.6 %
of test time, while the 759 tests between 0.5 s and 2 s are 43.4 %. The second group is what the per-test
`setUp` fixtures produce (a flat ≈0.5–0.7 s of hashing each). Fixing outliers alone cannot reach the targets;
fixing the flat per-test fixture cost can.

### By category

| Grouping | Group | Tests | Seconds | Share of time |
|---|---|---|---|---|
| TestCase kind | TestCase | 1948 | 1144.4 | 67.0 % |
| TestCase kind | TransactionTestCase | 119 | 563.3 | 33.0 % |
| TestCase kind | SimpleTestCase | 23 | 0.0 | 0.0 % |
| Primary purpose | Migration | 58 | 351.8 | 20.6 % |
| Primary purpose | Concurrency | 114 | 239.3 | 14.0 % |
| Primary purpose | Functional | 308 | 168.9 | 9.9 % |
| Primary purpose | Authorization | 239 | 138.7 | 8.1 % |
| Primary purpose | Security | 238 | 137.8 | 8.1 % |
| Primary purpose | Validation | 290 | 132.2 | 7.7 % |
| Primary purpose | Error handling | 170 | 117.1 | 6.9 % |
| Primary purpose | Authentication | 134 | 103.3 | 6.0 % |
| Business criticality | P0 | 955 | 1196.0 | 70.0 % |
| Business criticality | P1 | 950 | 393.0 | 23.0 % |
| Business criticality | P2 | 162 | 103.0 | 6.0 % |
| Business criticality | P3 | 23 | 15.7 | 0.9 % |

**FND-06 restated.** 119 `TransactionTestCase` tests (5.7 %) take 563.3 s (33.0 %). Migration tests are 58 tests
and 351.8 s (20.6 %): each one migrates a populated schema backwards and forwards with `MigrationExecutor` and
then restores it. Concurrency tests are 114 tests and 239.3 s (14.0 %).

**P0 tests are 45.7 % of tests and 70.0 % of time.** The expensive tests are overwhelmingly the important ones;
there is no cheap win from demoting slow low-value tests, because there are almost none (P3: 23 tests, 15.7 s).

## 5.5 Modules

![modules.png](charts/modules.png)

The full table is in 03 §3.3 and `data/module-summary.csv`. Five modules — `sitemcp.tests.test_unpublication`
(204.5 s), `core.tests` (187.1 s), `core.test_contact_migrations` (177.0 s), `core.test_album_admin` (110.1 s)
and `core.test_albums` (100.3 s) — are 38.5 % of the run.

## 5.6 Rankings

### Top 50 test classes by total time (class fixtures + tests)

| # | Class | Kind | Tests | setUpTestData s | Σ setUp s | Σ body s | Total s | Hashes | SQL |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `test_contact_migrations.ContactSettingsMigrationTests` | TTC | 14 | 0.0 | 0.0 | 109.4 | 177.0 | 0 | 8357 |
| 2 | `test_expansion_concurrency.ExpansionRaceTests` | TTC | 11 | 0.0 | 30.0 | 20.9 | 54.3 | 121 | 11699 |
| 3 | `tests.FieldPhotoTests` | TC | 20 | 1.3 | 0.0 | 44.8 | 46.2 | 25 | 3581 |
| 4 | `test_final_concurrency.SimultaneousPreparationTests` | TTC | 10 | 0.0 | 18.1 | 21.8 | 43.3 | 60 | 9108 |
| 5 | `test_unpublication.ListPublishedTests` | TC | 23 | 0.0 | 41.0 | 1.9 | 43.0 | 92 | 20611 |
| 6 | `test_expansion_hardening_concurrency.PreparationEvidenceRaceTests` | TTC | 9 | 0.0 | 25.8 | 14.0 | 42.6 | 99 | 9803 |
| 7 | `test_visibility.VisibilitySplitMigrationTests` | TTC | 5 | 0.0 | 0.0 | 26.9 | 33.8 | 0 | 1424 |
| 8 | `test_unpublication.RequestBindingTests` | TC | 16 | 0.0 | 28.0 | 1.1 | 29.3 | 65 | 14281 |
| 9 | `tests.GalleryLayoutTests` | TC | 14 | 0.0 | 0.0 | 26.3 | 26.4 | 0 | 3153 |
| 10 | `test_albums.BoundedReadTests` | TC | 7 | 1.3 | 0.5 | 22.3 | 24.3 | 0 | 16668 |
| 11 | `tests.FieldGalleryPageTests` | TC | 12 | 2.2 | 0.0 | 21.8 | 24.1 | 0 | 2796 |
| 12 | `test_unpublication.PublishedPreviewTests` | TC | 12 | 0.0 | 22.8 | 0.6 | 23.5 | 48 | 10492 |
| 13 | `test_indexing.DraftOnEveryRouteTests` | TC | 3 | 1.6 | 0.0 | 21.3 | 23.0 | 0 | 10940 |
| 14 | `test_unpublication.PermissionTests` | TC | 13 | 0.0 | 21.9 | 0.5 | 22.5 | 52 | 11362 |
| 15 | `test_unpublication.PrepareTests` | TC | 12 | 0.0 | 21.2 | 0.5 | 21.8 | 48 | 10529 |
| 16 | `test_publication.PublishTests` | TC | 25 | 0.0 | 17.1 | 4.6 | 21.8 | 102 | 3730 |
| 17 | `test_oauth.AuthorizationCodeFlowTests` | TC | 29 | 0.0 | 20.6 | 0.8 | 21.5 | 116 | 1497 |
| 18 | `test_final_concurrency.WithdrawalDuringExecutionTests` | TTC | 4 | 0.0 | 7.4 | 12.5 | 21.2 | 24 | 3427 |
| 19 | `test_unpublication.UnpublishTests` | TC | 11 | 0.0 | 19.7 | 1.4 | 21.2 | 44 | 10284 |
| 20 | `test_models.MigrationKeepsContentTests` | TTC | 1 | 0.0 | 0.0 | 11.7 | 18.7 | 0 | 885 |
| 21 | `test_migrations.PublicationRecordBackfillTests` | TTC | 5 | 0.0 | 0.2 | 11.0 | 18.5 | 0 | 1146 |
| 22 | `test_migrations.CatalogueExpansionMigrationTests` | TTC | 5 | 0.0 | 0.3 | 12.4 | 18.5 | 0 | 1145 |
| 23 | `test_album_admin.SelectionOrderTests` | TC | 25 | 0.0 | 8.2 | 7.9 | 16.2 | 29 | 8540 |
| 24 | `test_migrations.MigrationTests` | TTC | 3 | 0.0 | 0.2 | 10.7 | 15.1 | 0 | 778 |
| 25 | `test_attachments.AttachmentFetchRefusalTests` | TC | 19 | 0.0 | 14.0 | 0.4 | 14.5 | 76 | 772 |
| 26 | `test_album_admin.ThirtyPhotographsTests` | TC | 21 | 0.0 | 6.7 | 7.2 | 14.1 | 25 | 7371 |
| 27 | `test_albums.AlbumMigrationTests` | TTC | 2 | 0.0 | 0.1 | 13.0 | 14.0 | 0 | 3883 |
| 28 | `test_albums.RenderedQueryCountTests` | TC | 5 | 1.2 | 0.4 | 11.8 | 13.4 | 0 | 6229 |
| 29 | `test_unpublication.AuditTests` | TC | 7 | 0.0 | 12.6 | 0.7 | 13.4 | 28 | 6416 |
| 30 | `test_analytics.SettingTests` | TC | 3 | 0.0 | 0.0 | 12.5 | 12.5 | 0 | 15 |
| 31 | `test_leads.LeadMigrationTests` | TTC | 1 | 0.0 | 0.0 | 8.0 | 12.5 | 0 | 728 |
| 32 | `test_mcp.ToolBehaviourTests` | TC | 16 | 0.0 | 11.1 | 1.3 | 12.4 | 69 | 686 |
| 33 | `test_migrations.UnpublicationMigrationTests` | TTC | 3 | 0.0 | 0.1 | 7.4 | 12.4 | 0 | 721 |
| 34 | `test_mcp.TransportTests` | TC | 18 | 0.0 | 12.2 | 0.0 | 12.3 | 72 | 527 |
| 35 | `test_transactions.ConcurrencyTests` | TTC | 5 | 0.0 | 9.1 | 1.1 | 11.8 | 30 | 4426 |
| 36 | `test_unpublication.FeatureFlagTests` | TC | 6 | 0.0 | 11.2 | 0.3 | 11.5 | 24 | 5268 |
| 37 | `test_album_admin.PublishedPhotographIsFrozenTests` | TC | 15 | 1.2 | 7.9 | 1.9 | 11.2 | 30 | 3123 |
| 38 | `test_album_admin.AlbumUploadTests` | TC | 12 | 5.8 | 3.9 | 1.3 | 11.1 | 15 | 2194 |
| 39 | `test_album_admin.LostResponseTests` | TC | 21 | 0.0 | 6.9 | 3.8 | 10.8 | 25 | 4937 |
| 40 | `test_review_findings.BatchLifecycleTests` | TC | 14 | 0.0 | 9.9 | 0.6 | 10.6 | 57 | 756 |
| 41 | `test_albums_acceptance.Scenario01CompleteNewAlbum` | TC | 1 | 2.4 | 0.0 | 8.0 | 10.5 | 21 | 1592 |
| 42 | `test_album_publication.PreparingInAutocommitTests` | TTC | 3 | 0.0 | 8.9 | 0.2 | 10.0 | 3 | 6624 |
| 43 | `test_album_admin.RoleBehaviourTests` | TC | 12 | 1.2 | 7.1 | 1.5 | 9.9 | 24 | 3483 |
| 44 | `test_permissions.ConnectionsPageTests` | TC | 8 | 0.0 | 8.5 | 1.2 | 9.7 | 54 | 651 |
| 45 | `test_unpublication.ExistingWorkflowsStillWorkTests` | TC | 5 | 0.0 | 9.2 | 0.3 | 9.5 | 20 | 4427 |
| 46 | `test_permissions.EditorAndPublisherTests` | TC | 7 | 0.0 | 7.6 | 1.6 | 9.2 | 49 | 537 |
| 47 | `test_albums.GalleryFeedTests` | TC | 13 | 1.3 | 1.0 | 6.8 | 9.1 | 0 | 5056 |
| 48 | `test_batches.PublicationTests` | TC | 12 | 0.0 | 8.4 | 0.6 | 9.1 | 48 | 804 |
| 49 | `test_batches.UploadTests` | TC | 9 | 0.0 | 6.4 | 2.1 | 8.5 | 45 | 573 |
| 50 | `test_publication.MetadataEditingTests` | TC | 10 | 0.0 | 7.4 | 0.8 | 8.3 | 40 | 835 |

### Top 30 `setUp` operations (grouped by the most-derived `setUp` that runs)

| # | setUp entry point | Classes | Tests | Total s | Mean s / test | Hashes | Hash s | Hash share % | SQL | SQL s | Image encodes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `UnpublicationTestCase.setUp` | 10 | 109 | 194.6 | 1.79 | 436 | 71.6 | 36.8 | 92323 | 53.6 | 0 |
| 2 | `PublicationTestCase.setUp` | 9 | 80 | 57.8 | 0.72 | 320 | 55.3 | 95.6 | 2160 | 1.5 | 0 |
| 3 | `McpTestCase.setUp` | 7 | 63 | 43.0 | 0.68 | 252 | 41.3 | 95.9 | 1512 | 1.1 | 0 |
| 4 | `AlbumUploadTests.setUp` | 5 | 96 | 31.4 | 0.33 | 96 | 16.3 | 52.0 | 12864 | 8.1 | 0 |
| 5 | `RoleTestCase.setUp` | 6 | 28 | 30.7 | 1.10 | 168 | 29.2 | 95.0 | 1232 | 0.9 | 0 |
| 6 | `ExpansionRaceTests.setUp` | 1 | 11 | 30.0 | 2.73 | 121 | 18.8 | 62.5 | 8393 | 5.5 | 0 |
| 7 | `PreparationEvidenceRaceTests.setUp` | 1 | 9 | 25.8 | 2.86 | 99 | 15.4 | 60.0 | 7560 | 5.3 | 0 |
| 8 | `AttachmentTestCase.setUp` | 3 | 33 | 24.7 | 0.75 | 132 | 23.6 | 95.5 | 825 | 0.7 | 0 |
| 9 | `AuthorizationCodeFlowTests.setUp` | 1 | 29 | 20.6 | 0.71 | 116 | 19.9 | 96.5 | 638 | 0.4 | 0 |
| 10 | `SimultaneousPreparationTests.setUp` | 1 | 10 | 18.1 | 1.81 | 60 | 9.4 | 51.8 | 6460 | 4.5 | 0 |
| 11 | `BatchLifecycleTests.setUp` | 1 | 14 | 9.9 | 0.71 | 56 | 9.4 | 94.5 | 350 | 0.3 | 28 |
| 12 | `ConcurrencyTests.setUp` | 1 | 5 | 9.1 | 1.82 | 30 | 4.8 | 52.2 | 3115 | 2.2 | 0 |
| 13 | `PreparingInAutocommitTests.setUp` | 1 | 3 | 8.9 | 2.96 | 3 | 0.5 | 5.2 | 6159 | 4.0 | 6 |
| 14 | `PublicationTests.setUp` | 1 | 12 | 8.4 | 0.70 | 48 | 8.0 | 95.0 | 276 | 0.2 | 24 |
| 15 | `AlbumTestCase.setUp` | 18 | 111 | 8.0 | 0.07 | 0 | 0.0 | 0.0 | 6327 | 4.0 | 0 |
| 16 | `PublishedPhotographIsFrozenTests.setUp` | 1 | 15 | 7.9 | 0.52 | 30 | 5.2 | 66.6 | 2055 | 1.5 | 0 |
| 17 | `WithdrawalDuringExecutionTests.setUp` | 1 | 4 | 7.4 | 1.86 | 24 | 3.7 | 50.3 | 2668 | 1.9 | 0 |
| 18 | `StaleConfirmationTests.setUp` | 3 | 28 | 7.4 | 0.26 | 28 | 5.0 | 68.2 | 1736 | 1.2 | 0 |
| 19 | `RoleBehaviourTests.setUp` | 1 | 12 | 7.1 | 0.59 | 24 | 4.1 | 58.1 | 2556 | 1.6 | 12 |
| 20 | `PublicationEligibilityTests.setUp` | 1 | 10 | 7.1 | 0.71 | 40 | 6.8 | 96.1 | 220 | 0.2 | 0 |
| 21 | `ProcessCommandTests.setUp` | 1 | 9 | 6.7 | 0.74 | 36 | 6.4 | 95.8 | 234 | 0.2 | 0 |
| 22 | `AtomicEditTests.setUp` | 1 | 9 | 6.6 | 0.73 | 36 | 6.3 | 94.8 | 225 | 0.2 | 18 |
| 23 | `ConcurrencyTests.setUp` | 2 | 18 | 6.4 | 0.36 | 36 | 5.7 | 87.9 | 306 | 0.4 | 0 |
| 24 | `UploadTests.setUp` | 1 | 9 | 6.4 | 0.71 | 36 | 6.1 | 96.4 | 198 | 0.1 | 0 |
| 25 | `ConfirmationTests.setUp` | 1 | 9 | 6.3 | 0.70 | 36 | 5.9 | 93.4 | 342 | 0.2 | 18 |
| 26 | `IsolationTests.setUp` | 1 | 9 | 6.2 | 0.69 | 36 | 5.9 | 94.9 | 225 | 0.2 | 18 |
| 27 | `PublicationScopeTests.setUp` | 1 | 8 | 6.0 | 0.75 | 32 | 5.7 | 95.5 | 176 | 0.2 | 0 |
| 28 | `BilingualInterfaceTests.setUp` | 1 | 8 | 5.9 | 0.73 | 32 | 5.5 | 93.4 | 304 | 0.2 | 16 |
| 29 | `PlaceholderTests.setUp` | 1 | 8 | 5.7 | 0.71 | 32 | 5.4 | 96.0 | 184 | 0.1 | 0 |
| 30 | `StaleEditTests.setUp` | 1 | 8 | 5.5 | 0.69 | 32 | 5.1 | 93.4 | 320 | 0.2 | 16 |

### Top 30 shared class fixtures (grouped by the most-derived `setUpTestData`)

| # | Class fixture | Builds (fan-out) | Tests served | Total s | Mean s / build | Hashes | Hash s | SQL | SQL s |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `albums_base.AlbumsTestCase` | 40 | 156 | 85.5 | 2.14 | 160 | 28.3 | 35880 | 26.4 |
| 2 | `base.ContentTestCase` | 31 | 212 | 50.5 | 1.63 | 186 | 31.3 | 14477 | 10.4 |
| 3 | `test_albums.AlbumTestCase` | 32 | 291 | 38.3 | 1.20 | 0 | 0.0 | 24256 | 17.4 |
| 4 | `expansion_base.ExpansionTestCase` | 10 | 87 | 27.1 | 2.71 | 110 | 19.5 | 5720 | 4.2 |
| 5 | `test_albums_compat.AlbumVisibilityTestCase` | 13 | 69 | 16.3 | 1.26 | 0 | 0.0 | 9854 | 7.4 |
| 6 | `test_expansion_hardening.HardeningBase` | 5 | 35 | 13.5 | 2.71 | 60 | 9.9 | 2890 | 2.0 |
| 7 | `test_brand_video.BrandVideoBase` | 6 | 51 | 7.3 | 1.22 | 0 | 0.0 | 4548 | 3.2 |
| 8 | `test_expansion_acceptance.ExpansionAcceptance` | 1 | 7 | 3.1 | 3.08 | 11 | 2.0 | 759 | 0.6 |
| 9 | `test_expansion_multiagent.MultiAgentAcceptance` | 1 | 1 | 2.9 | 2.87 | 13 | 2.2 | 592 | 0.4 |
| 10 | `test_expansion_performance.ExpansionQueryCountTests` | 1 | 2 | 2.5 | 2.50 | 11 | 1.8 | 563 | 0.4 |
| 11 | `tests.FieldGalleryPageTests` | 2 | 26 | 2.3 | 1.13 | 0 | 0.0 | 1516 | 1.0 |
| 12 | `test_indexing.DraftOnEveryRouteTests` | 1 | 3 | 1.6 | 1.64 | 2 | 0.3 | 893 | 0.6 |
| 13 | `test_indexing.DraftAndPreviewTests` | 1 | 3 | 1.6 | 1.60 | 3 | 0.5 | 763 | 0.5 |
| 14 | `test_contact.ContactNumbersAdminTests` | 1 | 7 | 1.5 | 1.53 | 2 | 0.3 | 766 | 0.5 |
| 15 | `test_performance.QueryCountTests` | 1 | 3 | 1.5 | 1.52 | 6 | 1.0 | 458 | 0.3 |
| 16 | `tests.CatalogAdminTests` | 1 | 3 | 1.5 | 1.48 | 1 | 0.2 | 759 | 0.6 |
| 17 | `test_analytics.TagPlacementTests` | 1 | 9 | 1.4 | 1.37 | 0 | 0.0 | 758 | 0.6 |
| 18 | `test_contact.ContactButtonsTests` | 1 | 8 | 1.3 | 1.35 | 0 | 0.0 | 759 | 0.7 |
| 19 | `test_models.CategoryAdminDraftTests` | 1 | 1 | 1.3 | 1.34 | 1 | 0.2 | 759 | 0.5 |
| 20 | `test_leads.FormOnEveryPageTests` | 1 | 12 | 1.3 | 1.32 | 0 | 0.0 | 760 | 0.6 |
| 21 | `tests.BreadcrumbTests` | 1 | 2 | 1.3 | 1.31 | 0 | 0.0 | 758 | 0.6 |
| 22 | `tests.FieldPhotoTests` | 1 | 20 | 1.3 | 1.30 | 0 | 0.0 | 758 | 0.6 |
| 23 | `tests.MediaFilesTests` | 1 | 4 | 1.3 | 1.29 | 0 | 0.0 | 758 | 0.6 |
| 24 | `test_visibility.BehaviourPreservedTests` | 1 | 9 | 1.3 | 1.28 | 0 | 0.0 | 758 | 0.6 |
| 25 | `tests.PremiumInternalPagesTests` | 1 | 13 | 1.3 | 1.28 | 0 | 0.0 | 758 | 0.6 |
| 26 | `test_models.SupplyFieldsTests` | 1 | 3 | 1.2 | 1.25 | 0 | 0.0 | 758 | 0.6 |
| 27 | `test_leads.LeadFormTests` | 1 | 7 | 1.2 | 1.23 | 0 | 0.0 | 758 | 0.6 |
| 28 | `test_leads.DuplicateRuleTests` | 1 | 8 | 1.2 | 1.23 | 0 | 0.0 | 759 | 0.5 |
| 29 | `tests.MaintenancePageTests` | 1 | 5 | 1.2 | 1.23 | 0 | 0.0 | 758 | 0.6 |
| 30 | `test_analytics.EventTests` | 1 | 5 | 1.2 | 1.22 | 0 | 0.0 | 758 | 0.5 |

### Top 100 slowest tests

Setup = Django pre-setup + `setUp`; teardown = `tearDown` + cleanups + post-teardown (flush).

| # | ID | Test | Kind | Total s | Setup s | Body s | Teardown s | SQL | Hashes | Crit. |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | T0023 | `MigrationKeepsContentTests.test_existing_rows_survive_unchanged` | TTC | 18.69 | 0.00 | 11.70 | 6.99 | 885 | 0 | P0 |
| 2 | T0499 | `ContactSettingsMigrationTests.test_migrating_back_and_forward_again_archives_twice_and_keeps_the_first` | TTC | 14.07 | 0.00 | 9.42 | 4.65 | 669 | 0 | P0 |
| 3 | T0503 | `ContactSettingsMigrationTests.test_reversing_without_the_archive_keeps_what_the_settings_still_hold` | TTC | 13.64 | 0.00 | 8.82 | 4.82 | 662 | 0 | P0 |
| 4 | T0508 | `ContactSettingsMigrationTests.test_the_schedule_and_its_table_go_and_come_back` | TTC | 13.42 | 0.00 | 9.07 | 4.34 | 672 | 0 | P0 |
| 5 | T0495 | `ContactSettingsMigrationTests.test_a_fresh_installation_with_nothing_to_copy_migrates_cleanly` | TTC | 13.15 | 0.00 | 8.90 | 4.25 | 559 | 0 | P0 |
| 6 | T0502 | `ContactSettingsMigrationTests.test_reversing_puts_every_column_back_with_the_value_it_had` | TTC | 13.05 | 0.00 | 8.37 | 4.68 | 662 | 0 | P0 |
| 7 | T0728 | `FieldPhotoTests.test_removal_migration_archives_the_rows_and_leaves_everything_else` | TC | 13.05 | 0.00 | 13.04 | 0.01 | 552 | 0 | P0 |
| 8 | T0501 | `ContactSettingsMigrationTests.test_reversing_carries_back_what_was_edited_after_the_move` | TTC | 13.02 | 0.00 | 8.50 | 4.52 | 663 | 0 | P0 |
| 9 | T0497 | `ContactSettingsMigrationTests.test_an_existing_archive_is_never_quietly_replaced` | TTC | 13.00 | 0.00 | 8.43 | 4.57 | 626 | 0 | P0 |
| 10 | T0498 | `ContactSettingsMigrationTests.test_every_value_moves_across_and_nothing_entered_before_is_disturbed` | TTC | 12.96 | 0.00 | 8.38 | 4.58 | 573 | 0 | P0 |
| 11 | T0507 | `ContactSettingsMigrationTests.test_the_migration_stops_and_drops_nothing_if_the_archive_cannot_be_written` | TTC | 12.67 | 0.00 | 7.82 | 4.85 | 626 | 0 | P0 |
| 12 | T0496 | `ContactSettingsMigrationTests.test_a_value_already_entered_in_the_admin_is_never_overwritten` | TTC | 12.49 | 0.00 | 8.32 | 4.17 | 574 | 0 | P0 |
| 13 | T0569 | `LeadMigrationTests.test_old_requests_are_kept_as_legacy_without_invented_timestamps` | TTC | 12.48 | 0.00 | 8.00 | 4.48 | 728 | 0 | P0 |
| 14 | T0506 | `ContactSettingsMigrationTests.test_the_company_keeps_what_is_still_its_own` | TTC | 12.45 | 0.00 | 7.65 | 4.80 | 573 | 0 | P0 |
| 15 | T0505 | `ContactSettingsMigrationTests.test_the_columns_that_are_not_copied_are_archived_before_they_are_dropped` | TTC | 12.32 | 0.00 | 8.21 | 4.11 | 572 | 0 | P0 |
| 16 | T0514 | `DraftOnEveryRouteTests.test_the_same_urls_work_without_the_parameter_and_for_wagtail_users` | TC | 11.96 | 0.00 | 11.95 | 0.01 | 5793 | 0 | P0 |
| 17 | T0500 | `ContactSettingsMigrationTests.test_no_weekly_schedule_is_invented_from_the_hours_text` | TTC | 11.81 | 0.00 | 7.48 | 4.33 | 574 | 0 | P0 |
| 18 | T0632 | `VisibilitySplitMigrationTests.test_reversing_loses_the_distinction_and_republishes` | TTC | 10.60 | 0.00 | 8.81 | 1.79 | 359 | 0 | P0 |
| 19 | T0512 | `DraftOnEveryRouteTests.test_anonymous_and_non_wagtail_users_get_404_everywhere` | TC | 9.35 | 0.00 | 9.33 | 0.01 | 5141 | 0 | P0 |
| 20 | T0504 | `ContactSettingsMigrationTests.test_the_archive_folder_is_not_a_served_path` | TTC | 8.96 | 0.00 | 0.00 | 8.96 | 352 | 0 | P0 |
| 21 | T0729 | `FieldPhotoTests.test_removal_migration_stops_if_the_archive_cannot_be_written` | TC | 8.46 | 0.00 | 8.45 | 0.01 | 283 | 0 | P0 |
| 22 | T1329 | `Scenario01CompleteNewAlbum.test_scenario_1` | TC | 8.03 | 0.01 | 8.00 | 0.02 | 1592 | 21 | P1 |
| 23 | T0209 | `AlbumMigrationTests.test_reversing_drops_albums_and_keeps_every_photograph` | TTC | 7.12 | 0.05 | 6.56 | 0.51 | 1984 | 0 | P0 |
| 24 | T0208 | `AlbumMigrationTests.test_it_reverses_and_reapplies_without_touching_photographs` | TTC | 6.86 | 0.05 | 6.46 | 0.34 | 1899 | 0 | P0 |
| 25 | T0979 | `ExpansionRaceTests.test_admin_creating_the_relationship_while_a_publication_commits` | TTC | 6.75 | 3.11 | 3.33 | 0.30 | 1153 | 11 | P0 |
| 26 | T1188 | `MigrationTests.test_sitemcp_0010_widens_and_keeps_existing_tokens` | TTC | 6.50 | 0.07 | 4.33 | 2.10 | 256 | 0 | P0 |
| 27 | T1030 | `PreparationEvidenceRaceTests.test_supersession_between_the_recheck_and_the_fingerprint` | TTC | 6.47 | 2.94 | 3.21 | 0.32 | 1073 | 11 | P0 |
| 28 | T1031 | `PreparationEvidenceRaceTests.test_supersession_during_execution_waits_for_the_commit` | TTC | 6.43 | 2.80 | 3.31 | 0.32 | 1160 | 11 | P0 |
| 29 | T0332 | `SettingTests.test_measurement_id_accepts_only_a_measurement_id` | TC | 6.39 | 0.00 | 6.38 | 0.00 | 5 | 0 | P2 |
| 30 | T1027 | `PreparationEvidenceRaceTests.test_link_while_preparation_holds_the_batch_waits_then_invalidates` | TTC | 6.33 | 2.83 | 3.16 | 0.33 | 1051 | 11 | P0 |
| 31 | T1032 | `PreparationEvidenceRaceTests.test_supersession_while_preparation_holds_the_evidence_waits_then_invalidates` | TTC | 6.33 | 2.83 | 3.19 | 0.30 | 1073 | 11 | P0 |
| 32 | T0987 | `ExpansionRaceTests.test_source_superseded_while_an_update_commits` | TTC | 6.28 | 2.71 | 3.27 | 0.31 | 1053 | 11 | P0 |
| 33 | T0980 | `ExpansionRaceTests.test_linking_evidence_to_a_creation_while_it_publishes` | TTC | 6.28 | 2.69 | 3.28 | 0.31 | 1083 | 11 | P0 |
| 34 | T0986 | `ExpansionRaceTests.test_source_superseded_while_a_publication_commits` | TTC | 6.27 | 2.69 | 3.29 | 0.28 | 1084 | 11 | P0 |
| 35 | T0989 | `ExpansionRaceTests.test_withdrawal_racing_the_publication_of_a_creation` | TTC | 6.26 | 2.68 | 3.28 | 0.30 | 1081 | 11 | P0 |
| 36 | T0981 | `ExpansionRaceTests.test_pending_source_recorded_while_the_relationship_is_created` | TTC | 6.21 | 2.64 | 3.27 | 0.29 | 1082 | 11 | P0 |
| 37 | T0330 | `SettingTests.test_beacon_token_accepts_only_32_hex_characters` | TC | 6.14 | 0.00 | 6.13 | 0.00 | 5 | 0 | P2 |
| 38 | T0631 | `VisibilitySplitMigrationTests.test_photo_21_keeps_whichever_state_it_is_actually_in` | TTC | 6.10 | 0.00 | 4.86 | 1.24 | 284 | 0 | P0 |
| 39 | T1185 | `CatalogueExpansionMigrationTests.test_sitemcp_0010_widens_and_keeps_existing_tokens` | TTC | 6.06 | 0.07 | 4.02 | 1.98 | 256 | 0 | P0 |
| 40 | T0722 | `FieldPhotoTests.test_gallery_is_paginated_and_reads_one_page_at_a_time` | TC | 5.99 | 0.00 | 5.98 | 0.01 | 461 | 0 | P1 |
| 41 | T0229 | `BoundedReadTests.test_the_feed_reads_one_page_of_rows_however_large_the_gallery` | TC | 5.92 | 0.07 | 5.83 | 0.03 | 3686 | 0 | P1 |
| 42 | T1064 | `SimultaneousPreparationTests.test_two_simultaneous_restoration_preparations_leave_one_confirmation` | TTC | 5.86 | 1.84 | 3.36 | 0.66 | 996 | 6 | P0 |
| 43 | T0634 | `VisibilitySplitMigrationTests.test_the_migration_reverses` | TTC | 5.85 | 0.00 | 4.06 | 1.79 | 269 | 0 | P0 |
| 44 | T1054 | `PageSaveWindowTests.test_an_execution_cannot_slip_between_the_check_and_the_page_save` | TTC | 5.79 | 1.81 | 3.67 | 0.31 | 1021 | 6 | P0 |
| 45 | T0633 | `VisibilitySplitMigrationTests.test_the_backfill_changes_no_photograph_s_visibility` | TTC | 5.68 | 0.00 | 4.01 | 1.67 | 256 | 0 | P0 |
| 46 | T1183 | `CatalogueExpansionMigrationTests.test_sitecontent_0001_forward_and_reverse` | TTC | 5.62 | 0.07 | 3.75 | 1.81 | 294 | 0 | P0 |
| 47 | T0630 | `VisibilitySplitMigrationTests.test_an_unapproved_photo_can_still_be_published_afterwards` | TTC | 5.60 | 0.00 | 5.20 | 0.40 | 256 | 0 | P0 |
| 48 | T1065 | `WithdrawalDuringExecutionTests.test_linking_evidence_waits_and_is_refused_for_a_published_change` | TTC | 5.43 | 1.90 | 3.23 | 0.31 | 934 | 6 | P0 |
| 49 | T1063 | `SimultaneousPreparationTests.test_two_simultaneous_replacements_leave_one_confirmation` | TTC | 5.38 | 1.78 | 3.29 | 0.31 | 948 | 6 | P0 |
| 50 | T1261 | `HardeningRaceTests.test_concurrent_proposals_for_one_field_leave_one_proposal` | TTC | 5.35 | 1.93 | 3.12 | 0.31 | 810 | 6 | P0 |
| 51 | T1057 | `SimultaneousPreparationTests.test_different_publishers_prepare_independently` | TTC | 5.34 | 1.83 | 3.19 | 0.32 | 869 | 6 | P0 |
| 52 | T1056 | `SimultaneousPreparationTests.test_different_oauth_clients_prepare_independently` | TTC | 5.34 | 1.86 | 3.18 | 0.30 | 867 | 6 | P0 |
| 53 | T1067 | `WithdrawalDuringExecutionTests.test_replacing_the_proposal_waits` | TTC | 5.33 | 1.90 | 3.10 | 0.33 | 832 | 6 | P0 |
| 54 | T1062 | `SimultaneousPreparationTests.test_two_simultaneous_first_preparations_leave_one_confirmation` | TTC | 5.31 | 1.78 | 3.24 | 0.30 | 927 | 6 | P0 |
| 55 | T1058 | `SimultaneousPreparationTests.test_failed_replacement_racing_a_valid_preparation` | TTC | 5.31 | 1.84 | 3.19 | 0.28 | 888 | 6 | P0 |
| 56 | T1066 | `WithdrawalDuringExecutionTests.test_proposing_the_old_value_again_waits_and_uses_the_new_live_value` | TTC | 5.25 | 1.84 | 3.09 | 0.33 | 831 | 6 | P0 |
| 57 | T1068 | `WithdrawalDuringExecutionTests.test_withdrawing_in_review_waits_and_reports_the_publication` | TTC | 5.20 | 1.81 | 3.08 | 0.31 | 830 | 6 | P0 |
| 58 | T1186 | `MigrationTests.test_sitecontent_0001_forward_and_reverse` | TTC | 5.17 | 0.08 | 3.85 | 1.24 | 294 | 0 | P0 |
| 59 | T0231 | `BoundedReadTests.test_the_home_page_reads_eight_rows_however_many_ask_for_a_slot` | TC | 5.02 | 0.07 | 4.93 | 0.01 | 3539 | 0 | P1 |
| 60 | T1676 | `UnpublicationMigrationTests.test_existing_publication_records_survive_the_migration_both_ways` | TTC | 4.68 | 0.04 | 2.76 | 1.87 | 244 | 0 | P0 |
| 61 | T1678 | `UnpublicationMigrationTests.test_reversing_destroys_the_unpublication_audit_and_nothing_else_keeps_it` | TTC | 4.35 | 0.04 | 2.44 | 1.87 | 227 | 0 | P0 |
| 62 | T0318 | `RenderedQueryCountTests.test_the_second_page_costs_what_the_first_does` | TC | 4.29 | 0.07 | 4.21 | 0.01 | 2560 | 0 | P1 |
| 63 | T0757 | `HeadingOrderTests.test_technical_panels_use_h3_under_the_section_h2` | TC | 4.29 | 0.00 | 4.28 | 0.01 | 2279 | 0 | P2 |
| 64 | T0832 | `RefinementTests.test_every_internal_link_on_the_home_page_resolves` | TC | 4.28 | 0.00 | 4.27 | 0.01 | 2280 | 0 | P2 |
| 65 | T0232 | `BoundedReadTests.test_the_home_page_selection_is_limited_in_the_database` | TC | 4.19 | 0.06 | 4.12 | 0.01 | 3307 | 0 | P1 |
| 66 | T0990 | `LockOrderTests.test_admin_deleting_a_row_while_its_update_publishes` | TTC | 4.14 | 2.70 | 1.14 | 0.30 | 972 | 11 | P0 |
| 67 | T0230 | `BoundedReadTests.test_the_home_page_hydrates_only_the_cards_it_shows` | TC | 4.10 | 0.09 | 4.00 | 0.01 | 3307 | 0 | P1 |
| 68 | T1673 | `PublicationRecordBackfillTests.test_an_existing_record_is_described_as_the_browser_publication_it_was` | TTC | 4.06 | 0.04 | 2.18 | 1.84 | 224 | 0 | P0 |
| 69 | T1671 | `PublicationRecordBackfillTests.test_a_record_that_already_names_its_mechanism_is_left_alone` | TTC | 3.85 | 0.05 | 2.03 | 1.77 | 224 | 0 | P0 |
| 70 | T1331 | `Scenario03IndependentMembership.test_scenario_3` | TC | 3.75 | 0.01 | 3.73 | 0.01 | 1316 | 7 | P1 |
| 71 | T0753 | `GalleryLayoutTests.test_published_page_adds_the_links_in_both_languages` | TC | 3.63 | 0.00 | 3.62 | 0.01 | 400 | 0 | P2 |
| 72 | T0736 | `FooterAndMotionTests.test_footer_links_exist_and_none_is_a_placeholder` | TC | 3.62 | 0.00 | 3.61 | 0.01 | 1956 | 0 | P3 |
| 73 | T1674 | `PublicationRecordBackfillTests.test_going_back_undoes_only_what_it_did` | TTC | 3.62 | 0.05 | 2.38 | 1.19 | 238 | 0 | P0 |
| 74 | T0270 | `GalleryFeedTests.test_pagination_counts_cards_not_photographs` | TC | 3.60 | 0.07 | 3.51 | 0.02 | 2501 | 0 | P0 |
| 75 | T1033 | `PreparationEvidenceRaceTests.test_two_batches_publishing_one_relationship_link_only_the_winners_evidence` | TTC | 3.59 | 2.84 | 0.42 | 0.33 | 1240 | 11 | P0 |
| 76 | T1028 | `PreparationEvidenceRaceTests.test_mixed_batch_evidence_change_after_preparation_publishes_nothing` | TTC | 3.56 | 2.98 | 0.26 | 0.32 | 1106 | 11 | P0 |
| 77 | T1672 | `PublicationRecordBackfillTests.test_an_empty_table_migrates_both_ways` | TTC | 3.55 | 0.05 | 2.28 | 1.22 | 236 | 0 | P0 |
| 78 | T1344 | `Scenario14SafePreparation.test_scenario_14` | TTC | 3.53 | 2.99 | 0.21 | 0.33 | 2286 | 1 | P0 |
| 79 | T1341 | `Scenario12VisibilityDistinction.test_scenario_12` | TC | 3.49 | 0.01 | 3.47 | 0.01 | 1308 | 7 | P1 |
| 80 | T1187 | `MigrationTests.test_sitecontent_does_not_touch_existing_catalogue_rows` | TTC | 3.44 | 0.08 | 2.54 | 0.81 | 228 | 0 | P0 |
| 81 | T0988 | `ExpansionRaceTests.test_two_users_publishing_the_same_cell_from_two_batches` | TTC | 3.43 | 2.72 | 0.41 | 0.30 | 1166 | 11 | P0 |
| 82 | T0733 | `FieldPhotoTests.test_withdrawing_approval_removes_the_photo_everywhere_and_keeps_the_record` | TC | 3.42 | 0.00 | 3.42 | 0.01 | 375 | 0 | P1 |
| 83 | T1302 | `PreparingInAutocommitTests.test_preparing_a_publication_commits_nothing` | TTC | 3.42 | 3.03 | 0.07 | 0.33 | 2217 | 1 | P0 |
| 84 | T1675 | `PublicationRecordBackfillTests.test_nothing_else_about_the_record_is_touched` | TTC | 3.40 | 0.05 | 2.16 | 1.19 | 224 | 0 | P0 |
| 85 | T0842 | `SiteTests.test_every_page_renders_in_both_languages` | TC | 3.35 | 0.00 | 3.35 | 0.01 | 1512 | 0 | P2 |
| 86 | T1060 | `SimultaneousPreparationTests.test_preparation_racing_execution` | TTC | 3.35 | 1.83 | 1.21 | 0.30 | 909 | 6 | P0 |
| 87 | T1343 | `Scenario13MaterialImpactChange.test_scenario_13_unpublication` | TC | 3.34 | 0.01 | 3.32 | 0.01 | 1234 | 7 | P1 |
| 88 | T0715 | `FieldPhotoTests.test_a_home_page_revision_that_still_holds_the_old_rows_publishes_cleanly` | TC | 3.34 | 0.00 | 3.33 | 0.01 | 435 | 2 | P1 |
| 89 | T0982 | `ExpansionRaceTests.test_simultaneous_executions_of_one_operation_create_one_row` | TTC | 3.33 | 2.73 | 0.30 | 0.30 | 1077 | 11 | P0 |
| 90 | T1029 | `PreparationEvidenceRaceTests.test_supersession_after_the_check_and_before_the_lock_refuses_the_preparation` | TTC | 3.32 | 2.84 | 0.17 | 0.31 | 1043 | 11 | P0 |
| 91 | T1677 | `UnpublicationMigrationTests.test_published_photographs_are_unaffected_in_either_direction` | TTC | 3.32 | 0.04 | 2.19 | 1.09 | 250 | 0 | P0 |
| 92 | T0579 | `TurnstileTests.test_bypass_is_impossible_outside_debug` | TC | 3.32 | 0.00 | 3.31 | 0.01 | 5 | 0 | P0 |
| 93 | T0712 | `FieldGalleryPageTests.test_published_page_adds_the_links_in_both_languages` | TC | 3.31 | 0.00 | 3.31 | 0.01 | 400 | 0 | P1 |
| 94 | T1304 | `PreparingInAutocommitTests.test_the_simulation_itself_leaves_nothing_in_autocommit` | TTC | 3.31 | 2.96 | 0.04 | 0.31 | 2195 | 1 | P0 |
| 95 | T0228 | `BoundedReadTests.test_an_album_page_reads_only_its_own_photographs` | TC | 3.31 | 0.08 | 3.21 | 0.02 | 2578 | 0 | P1 |
| 96 | T1026 | `PreparationEvidenceRaceTests.test_conflicting_source_linked_before_the_lock_refuses_the_preparation` | TTC | 3.30 | 2.85 | 0.14 | 0.31 | 1026 | 11 | P0 |
| 97 | T1303 | `PreparingInAutocommitTests.test_preparing_an_unpublication_commits_nothing` | TTC | 3.30 | 2.89 | 0.07 | 0.34 | 2212 | 1 | P0 |
| 98 | T1034 | `PreparationEvidenceRaceTests.test_withdrawal_during_preparation_refuses_it` | TTC | 3.28 | 2.84 | 0.15 | 0.30 | 1031 | 11 | P0 |
| 99 | T0796 | `MediaFilesTests.test_no_public_page_links_to_an_original_upload` | TC | 3.21 | 0.00 | 3.20 | 0.01 | 416 | 0 | P1 |
| 100 | T0983 | `ExpansionRaceTests.test_simultaneous_preparations_leave_one_confirmation` | TTC | 3.18 | 2.69 | 0.20 | 0.29 | 998 | 11 | P0 |

## 5.7 Run-to-run variability

| Comparison | Result | Evidence |
|---|---|---|
| Three solo baselines, whole run | CV 1.39 %, spread 3.27 % | MEASURED |
| Per-test, P1 against P2_reverse (same instrumentation, different order), tests ≥ 0.2 s (1,307 tests) | median difference 8.0 %, 95th percentile 41.1 % | MEASURED |
| Sum of per-test time, P1 vs P2_reverse | 1707.7 s vs 1663.5 s (-2.59 %) | MEASURED |
| Outcome differences between any two of the complete runs | 0 | MEASURED |
| CI, identical commit, different runner | 1.05×–1.43× (06, FND-20) | VERIFIED |

**Consequence for acceptance criteria (15):** a single test's duration is not a reliable signal below ≈35 %
change; whole-run comparisons in this container are reliable to ≈3 %; comparisons across GitHub runners need
either several runs or a count-based metric (hash calls, SQL statements, fixture builds), which is why the
budgets in 12 and 15 are expressed in counts.

## 5.8 Bottleneck summary

| # | Bottleneck | Measured cost | Finding | Addressable by |
|---|---|---|---|---|
| 1 | Production PBKDF2 in tests | 615.5 s (30.4 %) | FND-01 | R-01 (measured −28.4 %), R-03 |
| 2 | Per-test `setUp` fixtures beyond hashing | 264.0 s non-hash `setUp` (13.0 %) | FND-03 | R-03, R-04 |
| 3 | Class fixtures rebuilt per small class | 311.8 s (15.4 %) incl. 98.5 s hashing | FND-04 | R-06 |
| 4 | Migration tests (58) | 351.8 s (17.4 % of the phase) | FND-06 | Keep; isolate in a shard (R-08) |
| 5 | Threaded concurrency tests + flush/rebuild | 239.3 s | FND-06 | Keep; R-01 removes their hashing; shard |
| 6 | Image encodes and renditions | ≤ 157.7 s (≤ 7.8 %) | FND-16 | R-05 (EXP-D: negligible in `sitemcp`; EXP-E: rejected; rendition work in `core.tests` remains unverified) |
| 7 | Single process on a 4-core runner | 3 idle cores | FND-02, FND-13 | R-10, R-11 |
| — | Disk I/O, network, memory, PostgreSQL server CPU | negligible | FND-02 | Not worth optimising |
