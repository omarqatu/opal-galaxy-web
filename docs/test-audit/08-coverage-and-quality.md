# 08 — Coverage and quality assessment

## 8.1 Statement and branch coverage (MEASURED)

One complete run of the unchanged suite under `coverage` 7.18.1 with `branch = True`, on PostgreSQL 17.12
(run COV: 2,090 tests, OK, 2,340.5 s — coverage measurement adds ≈16 % to a paired uninstrumented run).
Migrations and test files are excluded from the denominator. Data: `data/coverage-matrix.csv`.

| Scope | Statements | Missed | Statement coverage | Branches | Missed | Branch coverage |
|---|---|---|---|---|---|---|
| **All application code** | 11,548 | 805 | **93.0 %** | 3,822 | 555 | **85.5 %** |
| `sitemcp` | 4,576 | 319 | 93.0 % | 1,408 | 207 | 85.3 % |
| `sitecontent` | 3,631 | 349 | 90.4 % | 1,618 | 266 | 83.6 % |
| `core` | 2,820 | 106 | 96.2 % | 644 | 60 | 90.7 % |
| `catalog` | 416 | 22 | 94.7 % | 142 | 17 | 88.0 % |
| `opal` | 105 | 9 | 91.4 % | 10 | 5 | 50.0 % |

coverage.py's combined figure (statements and branches together) is 91.2 %.

### Lowest-covered files (≥ 20 statements)

| File | Stmts | Missed | Stmt % | Branches | Missed | Branch % | Tests executing it |
|---|---|---|---|---|---|---|---|
| `core/usage.py` | 80 | 22 | 72.5 | 26 | 12 | 53.8 | 18 |
| `sitecontent/resources.py` | 404 | 75 | 81.4 | 232 | 65 | 72.0 | 330 |
| `core/permissions.py` | 28 | 5 | 82.1 | 8 | 5 | 37.5 | 488 |
| `sitemcp/ai.py` | 101 | 18 | 82.2 | 24 | 4 | 83.3 | 32 |
| `sitecontent/audit.py` | 289 | 51 | 82.4 | 150 | 35 | 76.7 | 124 |
| `core/indexing.py` | 21 | 3 | 85.7 | 4 | 1 | 75.0 | 1053 |
| `sitecontent/sources.py` | 153 | 21 | 86.3 | 78 | 17 | 78.2 | 156 |
| `sitemcp/album_tools.py` | 119 | 16 | 86.6 | 18 | 6 | 66.7 | 54 |
| `sitecontent/admin_guard.py` | 72 | 9 | 87.5 | 26 | 8 | 69.2 | 40 |
| `sitemcp/views.py` | 259 | 32 | 87.6 | 108 | 22 | 79.6 | 602 |
| `sitemcp/albums.py` | 893 | 106 | 88.1 | 354 | 82 | 76.8 | 232 |
| `core/replacement.py` | 78 | 9 | 88.5 | 26 | 4 | 84.6 | 37 |
| `sitecontent/proposals.py` | 409 | 46 | 88.8 | 210 | 38 | 81.9 | 302 |
| `sitemcp/fetching.py` | 85 | 9 | 89.4 | 40 | 3 | 92.5 | 28 |

**FND-30 — Coverage is high and evenly spread; the gaps are in secondary paths (MEASURED).** No security-critical
module is below 93 % statements: `sitemcp/oauth.py` 99.4 %, `sitemcp/publication.py` 94.7 %,
`sitemcp/unpublication.py` 96.4 %, `core/visibility.py` 96.8 %, `sitecontent/permissions.py` 97.9 %. The
lowest files are `core/usage.py` (72.5 % — the "where is this photograph used" report), `sitecontent/resources.py`
(81.4 % — read-side resource rendering), `core/permissions.py` (82.1 %, branch 37.5 %), `sitemcp/ai.py` (82.2 % —
provider calls that are mocked) and `sitecontent/audit.py` (82.4 %). `opal/wsgi.py` (0 %) is not importable
from a test run and is not a gap. `core/permissions.py` deserves a look because it is small (28 statements),
permission-related and has the lowest branch coverage in the code base.

**Coverage is not the constraint on optimisation.** Because the percentages are this high, the acceptance rule
"coverage must not fall" (15) is meaningful and cheap to check: any fixture refactoring that accidentally stops
exercising a path will show up as a drop from 91.2 % / 85.5 %.

## 8.2 Functional coverage matrix

Tests per functional area by level, polarity and criticality (VERIFIED counts, INFERRED classes).

| Area | Functionality | Tests | Unit | Comp. | Integ. | System | Pos. | Neg. | Edge | P0 | Sec. critical | 0 asserts | 1 assert | Time s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F01 | Public website pages, navigation and design system | 143 | 0 | 24 | 119 | 0 | 107 | 33 | 3 | 0 | 19 | 0 | 11 | 52.7 |
| F02 | Search-engine indexing control (INDEXABLE_HOSTS, robots, canonical) | 21 | 0 | 3 | 18 | 0 | 12 | 8 | 1 | 21 | 0 | 0 | 2 | 32.4 |
| F03 | Quote form and lead capture (validation, spam rules, Turnstile, n8n webhook) | 62 | 7 | 17 | 38 | 0 | 27 | 27 | 8 | 43 | 2 | 0 | 7 | 15.0 |
| F04 | Contact settings, working hours, WhatsApp/call click log | 91 | 5 | 52 | 34 | 0 | 53 | 28 | 10 | 12 | 2 | 1 | 24 | 14.8 |
| F05 | Analytics tags (GA4, Cloudflare) and their privacy limits | 17 | 0 | 6 | 11 | 0 | 10 | 7 | 0 | 0 | 1 | 0 | 3 | 20.1 |
| F06 | Home-page brand video (rendering, editor switch, delivery endpoint) | 59 | 0 | 19 | 40 | 0 | 35 | 18 | 6 | 0 | 12 | 2 | 20 | 18.9 |
| F07 | Gallery visibility rule and published-image immutability | 114 | 0 | 58 | 56 | 0 | 67 | 42 | 5 | 39 | 33 | 1 | 18 | 111.5 |
| F08 | Gallery albums: models, rules, public album pages | 115 | 0 | 79 | 36 | 0 | 57 | 49 | 9 | 15 | 1 | 1 | 39 | 63.6 |
| F09 | Album editor in the Wagtail admin and the two gallery roles | 177 | 0 | 31 | 146 | 0 | 53 | 95 | 29 | 90 | 69 | 0 | 82 | 94.6 |
| F10 | Catalogue models, drafts and catalogue import | 32 | 0 | 11 | 21 | 0 | 18 | 11 | 3 | 2 | 0 | 0 | 9 | 3.3 |
| F11 | Photo batch upload pipeline, privacy confirmation, AI metadata, retention | 73 | 0 | 32 | 41 | 0 | 33 | 36 | 4 | 30 | 21 | 0 | 28 | 42.6 |
| F12 | MCP endpoint transport and gallery tools | 62 | 0 | 6 | 56 | 0 | 22 | 38 | 2 | 19 | 12 | 0 | 12 | 44.5 |
| F13 | OAuth 2.1 authorization server (discovery, registration, PKCE, tokens) | 63 | 0 | 9 | 54 | 0 | 19 | 38 | 6 | 63 | 63 | 0 | 27 | 33.6 |
| F14 | MCP permissions and role boundaries for ordinary accounts | 32 | 0 | 9 | 23 | 0 | 11 | 18 | 3 | 32 | 32 | 0 | 14 | 40.4 |
| F15 | Gallery publication (browser review page and MCP two-step publication) | 187 | 0 | 34 | 153 | 0 | 76 | 92 | 19 | 170 | 30 | 0 | 39 | 152.8 |
| F16 | Gallery unpublication and published-gallery browsing over MCP | 111 | 0 | 8 | 103 | 0 | 53 | 52 | 6 | 111 | 28 | 0 | 14 | 204.3 |
| F17 | MCP direct attachment upload (experimental) | 40 | 0 | 4 | 36 | 0 | 9 | 29 | 2 | 14 | 7 | 0 | 17 | 31.4 |
| F18 | Album management over MCP (service, tools, publication, compatibility) | 233 | 0 | 154 | 35 | 44 | 135 | 80 | 18 | 82 | 39 | 1 | 59 | 142.4 |
| F19 | Content MCP (proposals, audits, bulk publication, restoration) | 251 | 11 | 142 | 73 | 25 | 117 | 118 | 16 | 95 | 41 | 0 | 36 | 131.4 |
| F20 | Content MCP catalogue expansion (new brand x category rows) | 153 | 0 | 112 | 33 | 8 | 73 | 66 | 14 | 63 | 35 | 0 | 17 | 128.0 |
| F21 | Schema and data migrations on populated databases | 54 | 0 | 7 | 47 | 0 | 27 | 14 | 13 | 54 | 7 | 0 | 11 | 329.5 |

Reading the matrix:

* **Negative paths are well represented**: 899 of 2,090 tests (43 %) assert a refusal, an error or a
  non-event. In the areas where a missing refusal is a security defect (F09, F12–F17) negative tests outnumber
  positive ones.
* **System-level scenarios exist only for the MCP surfaces** (F18, F19, F20: 77 tests). The public website
  (F01–F06) has no multi-step scenario and no browser test in CI (FND-07).
* **Unit-level tests are almost absent** (23): the pure functions in `sitecontent/formatting.py`,
  `sitecontent/validation.py`, `core/clientip.py`, `sitemcp/fetching.py` (URL and address checks) are exercised
  through the database-backed stack. That is a cost issue (R-14), not a coverage issue.

## 8.3 Assertion quality

| Measure | Value | Evidence |
|---|---|---|
| Assertion calls written in test bodies | 6,080 (2.9 per test) | VERIFIED (AST) |
| Tests with no assertion call, own or via a helper | 6 | VERIFIED |
| Tests with exactly one | 489 | VERIFIED |
| Tests using `subTest` | 81 | VERIFIED |
| Tests asserting a query-count ceiling (`assertNumQueries`) | 5 | VERIFIED |
| Tests whose only check is a status code | not counted | NOT MEASURED |

### FND-31 — Six tests make no assertion (VERIFIED)

| ID | Test | Source |
|---|---|---|
| T0256 | `core.test_albums.EmptyAlbumTests.test_an_emptied_album_can_still_be_saved_and_edited` | core/test_albums.py:442@f6ad043 |
| T0396 | `core.test_brand_video.Validation.test_disabled_section_is_never_blocked_by_validation` | core/test_brand_video.py:236@f6ad043 |
| T0397 | `core.test_brand_video.Validation.test_either_video_alone_is_accepted` | core/test_brand_video.py:194@f6ad043 |
| T0448 | `core.test_contact.ContactNumbersModelTests.test_landlines_and_other_countries_are_accepted_alongside_uae_mobiles` | core/test_contact.py:61@f6ad043 |
| T0611 | `core.test_visibility.ImageImmutabilityTests.test_an_unapproved_photo_may_be_repointed_freely` | core/test_visibility.py:488@f6ad043 |
| T1432 | `sitemcp.tests.test_albums_final_review.Finding3MembershipIsAnsweredInSql.test_permissions_are_asked_only_about_the_albums_in_view` | sitemcp/tests/test_albums_final_review.py:335@f6ad043 |

Their names read as "this must be accepted / must not be blocked", so they are most likely *must-not-raise*
tests: they pass when the code under test completes without an exception. That is a legitimate but implicit
form of assertion — a refactoring that turned the call into a no-op would leave them green. Recommendation
(R-13): make the expectation explicit (assert the saved state, or wrap in a comment-documented "does not
raise" helper). Risk: none to behaviour. Open question Q-05.

### FND-32 — 489 tests rest on a single assertion (VERIFIED, mostly benign)

A single assertion is the right size for a focused negative test ("is refused with 403"), and most of the
489 are of that kind. They become a risk only where the single assertion is weaker than the test's name.
The mutation sample below is the direct check of that for the security-critical guarantees; a full review
of the 489 is not justified by the evidence.

### FND-33 — Mocks sit at the network edge, not inside the logic (VERIFIED)

112 tests patch something. The targets are outbound calls — `requests.get` (35), `socket.getaddrinfo` (34),
`core.leads.requests.post` (17), AI provider calls — plus a handful of internal functions patched to *inject a
failure* (to prove rollback) or to *pause a thread* (to provoke a race). No test replaces a permission check,
a token validation or a visibility rule with a mock. The suite therefore tests the real decision code, which
is why the optimisation plan forbids introducing such mocks (09 §9.3).

## 8.4 Mutation sample (MEASURED)

Twenty single-line faults were injected, one at a time, into a disposable copy of the repository; for each,
the tests whose bodies execute the mutated line (from the coverage contexts) were run on PostgreSQL 17 until
the first failure, each run on a freshly created test database. A mutant is *killed* when at least one test
fails; every kill was confirmed by a control run of the failing test on the unmutated copy (it must pass).
Tool: `tools/mutation_sample.py`; data: `data/mutation-sample.csv`. The tracked source was never modified.

A first attempt with `--keepdb` was discarded: from the seventh mutant onwards it reported kills that were in
fact `setUpClass` errors of a kept database emptied by an earlier `TransactionTestCase` flush (FND-35, 10 §10.4).
The figures below are from the repeated run.

**Result: 15 of 20 mutants killed, 5 survived.**

| Mutant | Location | Guarantee removed by the mutation | Verdict | Tests executing the line | First test that failed | Same test without the mutant |
|---|---|---|---|---|---|---|
| M01 | `sitemcp/oauth.py:260` | authorization code never expires | **KILLED** | 34 | `test_an_expired_code_is_refused` | passes without the mutant |
| M02 | `sitemcp/oauth.py:319` | access token never expires | **KILLED** | 397 | `test_an_expired_token_is_refused` | passes without the mutant |
| M03 | `sitemcp/oauth.py:264` | authorization code can be redeemed twice | **KILLED** | 34 | `test_a_code_cannot_be_used_twice` | passes without the mutant |
| M04 | `sitemcp/oauth.py:323` | revoked token stays active | **KILLED** | 403 | `test_a_revoked_token_stops_authenticating` | passes without the mutant |
| M05 | `sitemcp/oauth.py:352` | audience binding not checked on use | **KILLED** | 395 | `test_a_token_whose_audience_is_another_server_is_refused` | passes without the mutant |
| M06 | `sitemcp/oauth.py:354` | deactivated account's token accepted | **SURVIVED** | 394 | — |  |
| M07 | `sitemcp/oauth.py:173` | PKCE verifier not compared | **KILLED** | 31 | `test_a_wrong_verifier_is_refused` | passes without the mutant |
| M08 | `sitemcp/oauth.py:180` | scopes not limited to what the client may have | **KILLED** | 65 | `test_a_refresh_cannot_widen_the_scope` | passes without the mutant |
| M09 | `sitemcp/oauth.py:158` | audience host not compared | **KILLED** | 434 | `test_a_resource_naming_another_server_is_refused_at_authorization` | passes without the mutant |
| M10 | `sitemcp/oauth.py:330` | every token has every scope | **KILLED** | 390 | `test_14_ai_editor_proposes_and_a_person_publishes` | passes without the mutant |
| M11 | `sitemcp/publication.py:296` | another user's prepared publication can be claimed | **SURVIVED** | 30 | — |  |
| M12 | `sitemcp/publication.py:323` | another user's prepared publication can be executed | **SURVIVED** | 30 | — |  |
| M13 | `sitemcp/publication.py:325` | confirmation reference not checked | **KILLED** | 29 | `test_a_wrong_confirmation_reference_is_refused` | passes without the mutant |
| M14 | `sitemcp/publication.py:300` | expired or consumed request still usable | **KILLED** | 30 | `test_an_expired_request_is_refused` | passes without the mutant |
| M15 | `core/indexing.py:31` | every host is indexable | **KILLED** | 1053 | `test_no_tag_anywhere_while_no_host_is_indexable` | passes without the mutant |
| M16 | `core/visibility.py:81` | archived photograph still in the public feed (predicate) | **KILLED** | 255 | `test_every_combination_has_one_answer` | passes without the mutant |
| M17 | `core/visibility.py:197` | privately restricted album counted as public | **KILLED** | 39 | `test_an_album_behind_a_view_restriction_is_not_public` | passes without the mutant |
| M18 | `core/visibility.py:68` | unapproved photograph counted as approved (predicate) | **SURVIVED** | 1 | — |  |
| M19 | `sitecontent/permissions.py:79` | content permission not required | **KILLED** | 357 | `test_01_discover_capabilities_and_own_permissions` | passes without the mutant |
| M20 | `sitemcp/oauth.py:341` | non-Bearer authorization scheme accepted | **SURVIVED** | 404 | — |  |

### Surviving mutants

* **M06** — `sitemcp/oauth.py:354`: *deactivated account's token accepted*. 394 test bodies execute the line and none failed. `if not token.user.is_active:  →  if False:`
* **M11** — `sitemcp/publication.py:296`: *another user's prepared publication can be claimed*. 30 test bodies execute the line and none failed. `if record.user_id != user.pk:  →  if False:`
* **M12** — `sitemcp/publication.py:323`: *another user's prepared publication can be executed*. 30 test bodies execute the line and none failed. `if existing.user_id != user.pk:  →  if False:`
* **M18** — `core/visibility.py:68`: *unapproved photograph counted as approved (predicate)*. 1 test bodies execute the line and none failed. `return bool(photo.approved_for_publication)  →  return True`
* **M20** — `sitemcp/oauth.py:341`: *non-Bearer authorization scheme accepted*. 404 test bodies execute the line and none failed. `if len(parts) != 2 or parts[0].lower() != "bearer":  →  if len(parts) != 2:`

Each survivor is analysed in 8.5.

## 8.5 Analysis of surviving mutants

### FND-36 — M06: a token whose account is inactive is refused only through the revocation signal (MEASURED, VERIFIED in source)

`sitemcp/oauth.py:354` — `authenticate()` ends with `if not token.user.is_active: return None, "invalid_token"`.
Replacing the condition by `False` left all 394 tests that execute the line passing.

Why the tests do not notice: every test that deactivates an account does so with `user.save()`
(`sitemcp/tests/test_oauth.py:375–376, 418–419`, `test_permissions.py:284–301`, `test_unpublication.py:554`). Saving
fires `_revoke_on_deactivation` (`sitemcp/oauth.py:374–389`), which revokes the account's tokens, so the request is
already refused two lines earlier by `if not token.active`. The mutated line is the **second line of defence**
for the one path its own docstring names — `queryset.update(is_active=False)`, which sends no signal — and no
test takes that path.

| | |
|---|---|
| Is production behaviour wrong today? | No. The code is correct; the gap is in the tests |
| What would go unnoticed | A future edit that removes or inverts the `is_active` check: an account deactivated by a bulk update (or directly in the database) would keep working MCP access for the life of its tokens |
| Severity | Medium: defence-in-depth branch of a P0 guarantee (PC02/PC03) |
| Missing test (R-13) | Issue a token, deactivate the user with `User.objects.filter(pk=…).update(is_active=False)`, call the MCP endpoint: expect 401 `invalid_token`; and the token row must still be un-revoked, proving the check — not the signal — refused it |
| Cost | One test, ≈1 s |

### M11 and M12 — two redundant ownership checks that cover each other (MEASURED: killed together)

`sitemcp/publication.py:296` (`_claim`: `if record.user_id != user.pk`) and `sitemcp/publication.py:323` (`execute`:
`if existing.user_id != user.pk`) both refuse another user's prepared publication with the same message. Removing
either one alone changes nothing observable, because the other still refuses — so each single mutant survives.
Removing **both** (higher-order mutant M11+M12) is detected at once:

| Mutant | Verdict | Detected by |
|---|---|---|
| M11 alone | SURVIVED | — (M12's check still refuses) |
| M12 alone | SURVIVED | — (M11's check still refuses) |
| **M11 + M12** | **KILLED** | `test_a_request_belonging_to_someone_else_is_not_found`; control passes without the mutant |

**Conclusion: not a test gap.** The guarantee "another user's publication request is not found" is tested; the
code holds it twice (deliberate defence in depth around a row lock). No action, except that neither check
should be removed as "dead code" on the strength of a single-mutant result.

### FND-38 — M18: `visibility.is_approved` is asserted only on its true side (MEASURED, VERIFIED in source)

`core/visibility.py:68` — `return bool(photo.approved_for_publication)` → `return True`. One test executes
the line (`core/test_visibility.py:108`, `assertTrue` on an approved photograph); nothing asserts that an
unapproved photograph is *not* approved. The predicate has no caller in application code at the audited
commit (the visibility decisions go through `is_in_feed`, `is_available_for_placement` and the queryset
filters, whose mutants M16 and M17 were killed), so nothing public depends on it today.

| | |
|---|---|
| Severity | Low (documented helper, currently unused by the application) |
| Missing test (R-13) | `assertFalse(visibility.is_approved(photo(approved_for_publication=False)))`, or add the predicate to the existing every-combination matrix test |

### FND-37 — M20: the authorization scheme is not pinned by a test that carries a valid token (MEASURED)

`sitemcp/oauth.py:341` — `if len(parts) != 2 or parts[0].lower() != "bearer"`. Dropping the scheme
comparison left all 404 executing tests passing. The existing test of malformed
headers (`sitemcp/tests/test_oauth.py:381`) sends `"Basic abc"` and `"Token abc"`, whose *credential* is not a valid
token, so they are refused later by the token lookup whether or not the scheme is checked.

| | |
|---|---|
| Is production behaviour wrong today? | No |
| What would go unnoticed | Accepting `Basic <valid token>` or `Token <valid token>`. The token itself must still be valid, so this is a protocol-strictness regression, not an authentication bypass |
| Severity | Low |
| Missing test (R-13) | With a freshly issued valid token, `authenticate("Basic " + token)` and `authenticate("Token " + token)` must return `invalid_token` |

**Reading the sample.** 15 of 20 single mutants were detected, each by a test whose name states the
guarantee that was removed (see the table). Of the 5 survivors, two (M11, M12) are redundant checks that are
detected when removed together, and 3 (M06, M18, M20) are genuine gaps: places where the code is right today
but no test would notice it going wrong. All 3 are cheap to close (three small tests, R-13). Counting the redundant
pair as covered, 17 of 20 guarantees in the sample are defended. This is strong — though not perfect —
evidence that the suite's security-critical assertions are real, and it is the reason the optimisation plan
treats those tests as protected. It is a sample of 20 hand-picked mutants, not a mutation score (L-06).


## 8.6 Flakiness and determinism

| Evidence | Result |
|---|---|
| Complete serial executions of all 2,090 tests in this audit (3 baselines, profile, fast hasher, coverage, shuffled, reversed) | 8 runs, 0 failures, 0 errors |
| Complete parallel executions (2, 4, auto workers; 4 workers with the fast hasher) | 4 runs, the same single failure in each: the order-dependent test of FND-18 (10) |
| In-memory media experiment (EXP-E) | 22 failures caused by the experiment itself, not by the suite |
| Outcome differences between default, shuffled (`--shuffle 20261228`) and reversed order | 0 |
| Outbound network connections attempted | 0 |
| Tests reading wall-clock values / calling `sleep` / racing real threads on purpose | 54 / 2 / 64 |
| CI history: failed runs of 163 | 4 (2.5 %); none was re-run to green, i.e. none was treated as a flake |

**FND-34 (MEASURED).** No flaky (non-deterministic) test was observed. One test is *deterministically* order-dependent (FND-18): it fails whenever its predecessor in the same process ended on an Arabic request, which only the parallel distribution of classes produced. The structural risk factors are the 64 threaded tests,
which synchronise with `threading.Barrier`/`Event` and database row locks (ten test modules use them; one helper
staggers thread starts with `time.sleep`, `sitecontent/tests/test_admin_concurrency.py:202`), and they have been stable under three orderings
and under four-way CPU contention during this audit.

## 8.7 Quality assessment summary

| Dimension | Assessment | Basis |
|---|---|---|
| Statement / branch coverage | High (93.0 % / 85.5 %) | MEASURED |
| Negative-path coverage | High (43 % of tests) | INFERRED classification |
| Fault detection on security guarantees | Good: 15 of 20 sampled mutants killed; 5 survivors = 1 redundant pair + 3 genuine gaps (8.5) | MEASURED (sample of 20) |
| Assertion strength | Good; 6 implicit tests to make explicit | VERIFIED |
| Mock discipline | Good; edge-only | VERIFIED |
| Isolation and determinism | Good; one order-dependent test (FND-18) | MEASURED |
| Readability / intent | High: sentence names, 349 docstrings, class-level rationale comments | VERIFIED |
| Maintainability of fixtures | Medium: four deep base-class chains carry 62 % of tests | VERIFIED |
| Browser-level behaviour | Not gated | VERIFIED |
