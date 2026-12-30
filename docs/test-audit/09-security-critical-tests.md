# 09 — Security-critical and protected tests

Data: `data/protected-tests.csv` — **1,324 of 2,090 tests (63.3 %)**, 1395 s of per-test time
(82 %). A protected test is one whose weakening could let a security or business-critical regression
through unnoticed. Protection does not forbid making such a test *cheaper*; it restricts *how*.

## 9.1 Rule of selection (INFERRED, deliberately over-inclusive)

A test enters the register when its module, class, name, docstring or assertions match one of the eighteen
categories below (`tools/build_registers.py`), plus two structural rules: every `TransactionTestCase` that is
not a migration test is added to *Transaction integrity*, and every test that starts a thread is added to
*Concurrent modifications*. The matching is by vocabulary, so the register errs towards inclusion: some rows
are there because a word such as "kept" or "record" appears, not because the test guards that category's risk.
That bias is intended — a wrongly protected test costs nothing, a wrongly unprotected one may. Confidence per
row is recorded as *Medium*.

## 9.2 Categories

| ID | Category | What a regression would mean | Tests | Per-test time (s) |
|---|---|---|---|---|
| PC01 | Authentication | Unauthenticated access to admin, review pages or /mcp | 50 | 73 |
| PC02 | OAuth 2.1 | Token theft, client impersonation, authorization-code interception | 115 | 78 |
| PC03 | Authorization and scopes | A connector acts beyond what a person consented to | 147 | 88 |
| PC04 | Privilege boundaries | An ordinary account gains editor/publisher/superuser capability | 32 | 40 |
| PC05 | Object-level permissions | One user reads or changes another user's batch, album or proposal | 63 | 52 |
| PC06 | Privacy acknowledgements | Photographs accepted or published without the person's privacy confirmation | 67 | 39 |
| PC07 | Publication approval | Content reaches the public site without a person's explicit approval | 244 | 147 |
| PC08 | Unpublication | Photographs or albums removed from (or left on) the public site incorrectly | 261 | 352 |
| PC09 | Album visibility | Draft or disabled albums, or unapproved photographs inside albums, become public | 240 | 164 |
| PC10 | Content management permissions | Website content changed or published by an account without the role | 88 | 36 |
| PC11 | Audit trails | A publication, unpublication or content change leaves no attributable record | 166 | 165 |
| PC12 | Transaction integrity | A partial write survives a failure (half-published batch, half-applied change) | 110 | 295 |
| PC13 | Request expiration | A stale prepared decision is executed after its validity window | 72 | 48 |
| PC14 | Fingerprint validation | What is executed differs from what the person was shown and confirmed | 94 | 88 |
| PC15 | Replay prevention | One confirmation or code is used more than once | 56 | 56 |
| PC16 | Concurrent modifications | Simultaneous actors corrupt state or both succeed where one must lose | 169 | 348 |
| PC17 | Data loss prevention | Production rows or files are lost or silently rewritten (migrations, restores, replacements) | 176 | 407 |
| PC18 | Production configuration | Indexing, debug, cookie, feature-flag or spam-control configuration fails open | 147 | 121 |

A test may be in several categories (696 in one, 378 in two, 250 in three or more), so the
column does not sum to 1,324.

| Criticality of protected tests | Tests |
|---|---|
| Business P0 | 830 |
| Business P1 | 476 |
| Business P2 / P3 | 18 |
| Security Critical | 388 |
| Security High | 139 |
| Modification risk High | 686 |

## 9.3 What may and may not be changed

**Never, for any protected test (and by default for every test):**

1. Remove, skip, mark as expected failure, or exclude from the pull-request gate.
2. Remove or loosen an assertion, a negative path, or an expected status/exception.
3. Replace the real endpoint, the real OAuth token exchange, the real permission check, the real row lock or
   the real migration by a mock or stub.
4. Change a settings override that establishes the condition under test (feature flags, `INDEXABLE_HOSTS`,
   `SITE_BASE_URL`, expiry windows).
5. Move a test from PostgreSQL 17 to another database or to an in-memory substitute.

**Permitted approaches, by group** (the *Permitted optimization approach* column carries the text for each row):

| Group | Tests | Permitted | Not permitted |
|---|---|---|---|
| Fixture-cost changes only | 859 | Fixture-cost changes only: faster test-only password hasher, class-level fixtures (setUpTestData), reused image bytes, parallel workers. Assertions, negative paths, HTTP/JSON-RPC route and settings overrides stay byte-identical. | Any change to assertions, routes, settings overrides |
| Keep real threads and real PostgreSQL connections | 169 | Keep real threads and real PostgreSQL connections. May run in a dedicated serial shard; never mock the lock. | Mocking the lock; reducing thread counts without proof the race is still provoked; converting to `TestCase` |
| Migration tests stay on MigrationExecutor against PostgreSQL | 161 | Migration tests stay on MigrationExecutor against PostgreSQL 17. May run in their own shard; schema must be returned to the newest state (existing addCleanup). | Replacing `MigrationExecutor` by direct model manipulation; skipping the reverse direction |
| Hashing and fixture reuse only | 102 | Hashing and fixture reuse only. Token issuance, PKCE verification and rotation must keep running through the real endpoints; never stub sitemcp.oauth. | Stubbing `sitemcp.oauth`; pre-minted tokens that bypass `/mcp/token/` where the flow itself is under test |
| Keep TransactionTestCase where the test relies on real commi | 33 | Keep TransactionTestCase where the test relies on real commits; may move to a dedicated shard. Do not convert to TestCase without proving on_commit/locking semantics are not what is asserted. | Converting to `TestCase` without proving `on_commit`/lock semantics are not what is asserted |

**Why the test-only hasher (R-01) is compatible with protection.** The experiment that produced the −28.4 %
measurement (EXP-A) changed only `PASSWORD_HASHERS` and ran all 2,090 tests, including all 1,324 protected
ones, with zero failures: no test in this suite asserts on the hashing algorithm, iteration count or hash
format. What must be added with R-01 is the opposite guard (R-02): a test that imports the settings *without*
the test switch and asserts the first hasher is PBKDF2, so that the fast hasher can never reach production.
The suite already has the mechanism for this — five tests import settings in a subprocess with a controlled
environment.

## 9.4 Required safeguards for any change touching a protected test

Recorded per row in the *Required regression safeguards* column; in summary:

| Safeguard | How it is checked | Tool |
|---|---|---|
| Same set of test identifiers (or an explicit, reviewed list of differences) | Diff of the static inventory before and after | `tools/static_inventory.py` |
| Same number of assertion calls per test | Same diff — the inventory records assertion calls per test | `tools/static_inventory.py` |
| Same outcome for every test | Full run on PostgreSQL 17 | CI `test` job |
| Same behaviour reached | Per-test SQL statement count for the *body* phase unchanged within tolerance; fixture phases may fall | `tools/audit_runner.py` |
| Tests still detect the faults they exist for | The mutation sample (08 §8.4) re-run: every mutant killed before is still killed | `tools/mutation_sample.py` |
| Statement and branch coverage not lower | Coverage run compared with 91.2 % / 85.5 % | `coverage` |

## 9.5 The highest-value protected tests by time

The protected tests that cost the most are where the pressure to "simplify" will be greatest; they are listed so
that the pressure is anticipated. Full list: `data/protected-tests.csv`.

| ID | Test | Categories | Business | Security | Time s | Risk |
|---|---|---|---|---|---|---|
| T0023 | `MigrationKeepsContentTests.test_existing_rows_survive_unchanged` | PC08, PC17 | P0 | Medium | 18.7 | High |
| T0499 | `ContactSettingsMigrationTests.test_migrating_back_and_forward_again_archives_twice_and_keeps_the_first` | PC15, PC17 | P0 | Medium | 14.1 | High |
| T0503 | `ContactSettingsMigrationTests.test_reversing_without_the_archive_keeps_what_the_settings_still_hold` | PC17 | P0 | Medium | 13.6 | High |
| T0508 | `ContactSettingsMigrationTests.test_the_schedule_and_its_table_go_and_come_back` | PC17 | P0 | Medium | 13.4 | High |
| T0495 | `ContactSettingsMigrationTests.test_a_fresh_installation_with_nothing_to_copy_migrates_cleanly` | PC17 | P0 | Medium | 13.1 | High |
| T0502 | `ContactSettingsMigrationTests.test_reversing_puts_every_column_back_with_the_value_it_had` | PC17 | P0 | Medium | 13.1 | High |
| T0728 | `FieldPhotoTests.test_removal_migration_archives_the_rows_and_leaves_everything_else` | PC17 | P0 | Medium | 13.1 | High |
| T0501 | `ContactSettingsMigrationTests.test_reversing_carries_back_what_was_edited_after_the_move` | PC17 | P0 | Medium | 13.0 | High |
| T0497 | `ContactSettingsMigrationTests.test_an_existing_archive_is_never_quietly_replaced` | PC17 | P0 | Medium | 13.0 | High |
| T0498 | `ContactSettingsMigrationTests.test_every_value_moves_across_and_nothing_entered_before_is_disturbed` | PC17, PC18 | P0 | Medium | 13.0 | High |
| T0507 | `ContactSettingsMigrationTests.test_the_migration_stops_and_drops_nothing_if_the_archive_cannot_be_written` | PC17 | P0 | Medium | 12.7 | High |
| T0496 | `ContactSettingsMigrationTests.test_a_value_already_entered_in_the_admin_is_never_overwritten` | PC17 | P0 | Medium | 12.5 | High |
| T0569 | `LeadMigrationTests.test_old_requests_are_kept_as_legacy_without_invented_timestamps` | PC11, PC17 | P0 | Critical | 12.5 | High |
| T0506 | `ContactSettingsMigrationTests.test_the_company_keeps_what_is_still_its_own` | PC17 | P0 | Medium | 12.4 | High |
| T0505 | `ContactSettingsMigrationTests.test_the_columns_that_are_not_copied_are_archived_before_they_are_dropped` | PC17 | P0 | Medium | 12.3 | High |
| T0514 | `DraftOnEveryRouteTests.test_the_same_urls_work_without_the_parameter_and_for_wagtail_users` | PC09, PC18, PC16 | P0 | High | 12.0 | High |
| T0500 | `ContactSettingsMigrationTests.test_no_weekly_schedule_is_invented_from_the_hours_text` | PC17 | P0 | Medium | 11.8 | High |
| T0632 | `VisibilitySplitMigrationTests.test_reversing_loses_the_distinction_and_republishes` | PC12, PC17 | P0 | Medium | 10.6 | High |
| T0512 | `DraftOnEveryRouteTests.test_anonymous_and_non_wagtail_users_get_404_everywhere` | PC01, PC09, PC18 | P0 | High | 9.3 | Medium |
| T0504 | `ContactSettingsMigrationTests.test_the_archive_folder_is_not_a_served_path` | PC17 | P0 | Medium | 9.0 | High |
| T0729 | `FieldPhotoTests.test_removal_migration_stops_if_the_archive_cannot_be_written` | PC12, PC17 | P0 | Medium | 8.5 | High |
| T1329 | `Scenario01CompleteNewAlbum.test_scenario_1` | PC05, PC09, PC16 | P1 | Low | 8.0 | High |
| T0209 | `AlbumMigrationTests.test_reversing_drops_albums_and_keeps_every_photograph` | PC17 | P0 | Medium | 7.1 | High |
| T0208 | `AlbumMigrationTests.test_it_reverses_and_reapplies_without_touching_photographs` | PC09, PC17 | P0 | Medium | 6.9 | High |
| T0979 | `ExpansionRaceTests.test_admin_creating_the_relationship_while_a_publication_commits` | PC12, PC16 | P0 | Medium | 6.7 | High |

Twenty-one of these twenty-five are migration tests. They are slow because they do real work (reverse a
migration on a populated schema, assert on the data, re-apply, assert again) and they protect the one class
of failure that cannot be undone by a redeploy: loss or silent rewriting of production rows. They stay as they
are; the plan gives them their own shard (R-08) instead of making them cheaper.

## 9.6 Tests that are not in the register

766 tests are unprotected by this rule: mostly public-page rendering, localisation, the contact and
working-hours models, analytics tags, catalogue import and formatting audits. "Unprotected" means only that
the stricter change rules of 9.3 are not mandatory for them; nothing in this audit recommends removing any of
them, and the default acceptance criteria in 15 still apply.
