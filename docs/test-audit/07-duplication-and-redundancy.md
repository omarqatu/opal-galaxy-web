# 07 — Duplication and redundancy analysis

Data: `data/duplicate-groups.csv` (70 groups, 182 member tests). Method (`tools/build_inventory.py`):
every test body is normalised (comments and whitespace removed; a second pass also replaces string and number
literals by placeholders) and hashed; inherited executions are found from the class hierarchy. Groups are
candidates for *review* — **no test is recommended for removal on the basis of similarity alone**, and this
audit changed no test.

## 7.1 Summary

| Classification | Groups | Member tests | Current cost (s) | Evidence | Recommendation |
|---|---|---|---|---|---|
| Inherited re-execution: a concrete test class is subclassed, so its tests run again in the subclass | 57 | 155 (98 redundant executions) | 82.4 for the redundant executions | VERIFIED | Consolidate (R-23) |
| Same statement shape, different literals | 11 | 23 | 14.7 | INFERRED | Review for parameterisation; low priority |
| Exact body duplicate | 2 | 4 | 0.12 | VERIFIED | None — distinguished by method-level settings decorators (7.4) |
| Near-duplicates beyond the above (semantic) | not searched exhaustively | — | — | NOT MEASURED | See 7.5 |

## 7.2 FND-17 — 98 test executions are identical re-runs caused by subclassing concrete test classes (VERIFIED)

Ten subclasses inherit from a class that itself contains tests, in order to reuse its helper methods and
fixture. Django's loader then collects the parent's tests again under the subclass. For every one of the
57 affected methods the audit compared, mechanically, the `setUp`/`setUpTestData` chain and the
class-level `override_settings` of the subclass with those of the defining class, and checked whether the
method reads a class attribute the subclass redefines. **In all 57 groups they are identical**: the
re-execution runs the same code against the same fixture under the same settings and can observe nothing new.

| Subclass | Inherits tests from | Module | Redundant executions | Cost (s) |
|---|---|---|---|---|
| `GalleryLayoutTests` | `FieldGalleryPageTests` | `core.tests` | 12 | 22.7 |
| `CatalogueExpansionMigrationTests` | `MigrationTests` | `sitecontent.tests.test_migrations` | 3 | 14.9 |
| `SelectionOrderTests` | `ThirtyPhotographsTests` | `core.test_album_admin` | 9 | 8.7 |
| `ConcurrentEditTests` | `ConcurrencyTests` | `sitemcp.tests.test_review_findings` | 8 | 6.4 |
| `UploadedIntoAnAlbumIsForThatAlbumTests` | `AlbumUploadTests` | `core.test_album_admin` | 12 | 5.6 |
| `SelectionOrderTests` | `AlbumUploadTests` | `core.test_album_admin` | 12 | 5.4 |
| `LostResponseTests` | `AlbumUploadTests` | `core.test_album_admin` | 12 | 5.4 |
| `ThirtyPhotographsTests` | `AlbumUploadTests` | `core.test_album_admin` | 12 | 5.2 |
| `MobileChooserTests` | `ChooserTests` | `core.test_album_admin` | 8 | 3.0 |
| `MaterialImpactBindingTests` | `StaleConfirmationTests` | `sitemcp.tests.test_albums_compat` | 5 | 2.7 |
| `WholeSelectionImpactTests` | `StaleConfirmationTests` | `sitemcp.tests.test_albums_compat` | 5 | 2.5 |
| **Total** | | | **98** | **82.4** |

`SelectionOrderTests` inherits through two levels (`ThirtyPhotographsTests` → `AlbumUploadTests`), so the 14
`AlbumUploadTests` methods run five times each.

**What consolidation means (R-23).** Move the helpers (`upload`, `bulk_post`, `attempt`, the shared `setUp`) into
a base class or mixin that defines no tests, and let the sibling classes inherit from that. Every distinct test
function keeps running exactly once in its defining class. The number of *executed* tests falls from 2,090 to
1,992 while the number of *distinct test functions* (1,992) is unchanged — the acceptance rule in 15 that the
test count must not fall has to be applied to distinct functions for this one change, and the pull request
must list the 98 identifiers. Measured saving: ≈82 s per run (4.1 %); with R-01 in place the
saving shrinks in proportion. Coverage impact: none expected (same lines, same fixture); to be confirmed by an
identical statement/branch coverage total before and after.

**Risk.** Low, with one caveat recorded as an open question (16, Q-04): the comparison is structural. If a
subclass was *intended* to re-run the parent's tests against a different condition and the difference was lost
or never implemented, consolidation would make that omission permanent rather than visible. The three largest
pairs should be confirmed by the author's intent: `GalleryLayoutTests` ← `FieldGalleryPageTests`,
`CatalogueExpansionMigrationTests` ← `MigrationTests`, and `ConcurrentEditTests` ← `ConcurrencyTests`.

## 7.3 Same shape, different literals (11 groups)

Pairs or triples whose bodies are identical after literals are replaced by placeholders. Each member checks a
different input or boundary, so they are **not redundant**; the question is only whether a table of cases
(`subTest`) would be clearer. Total cost 14.7 s — there is no performance reason to touch them.

| Group | Members | Shared assertion | Cost s |
|---|---|---|---|
| DG060 | `PageAuthorityTests.test_neither_role_can_open_the_gallery_page_for_editing`<br/>`RoleBehaviourTests.test_neither_role_can_edit_a_page_outside_the_gallery` | `self.assertIn(answer.status_code, (302, 403))` | 1.4208 |
| DG061 | `RoleBehaviourTests.test_both_roles_can_add_an_album_under_the_gallery`<br/>`RoleBehaviourTests.test_both_roles_can_open_an_album_to_edit_it` | `self.assertEqual(answer.status_code, 200)` | 1.6032 |
| DG062 | `Delivery.test_end_past_the_file_is_clamped`<br/>`Delivery.test_range_past_the_end_is_unsatisfiable` | `self.assertEqual(response.status_code, 206) \| self.assertEqual(response['Content-Range'], ` | 0.6208 |
| DG063 | `Delivery.test_the_file_name_must_match_the_id`<br/>`UnrelatedMediaUnchanged.test_original_images_are_still_admin_only` | `self.assertEqual(self.client.get(f'/video/{self.landscape.pk}/something-else.mp4').status_` | 0.3861 |
| DG064 | `DesignFoundationTests.test_styleguide_hidden_on_an_indexed_site`<br/>`SiteTests.test_unknown_product_404` | `self.assertEqual(self.client.get('/styleguide/').status_code, 404)` | 0.0762 |
| DG065 | `RevertingProposalTests.test_a_b_b_leaves_exactly_one_proposal`<br/>`RevertingProposalTests.test_a_b_c_replaces` | `self.assertEqual([c.proposed_value for c in self.proposed(batch)], ['B'])` | 0.0621 |
| DG066 | `AttachmentFetchRefusalTests.test_a_file_that_is_not_an_image_is_refused_by_the_existing_validation`<br/>`AttachmentFetchRefusalTests.test_a_non_image_content_type_from_the_server_is_refused`<br/>`AttachmentFetchRefusalTests.test_an_empty_body_is_refused` | `self.assert_refused(self.upload(responses=responses), contains='not a photograph')` | 2.5031 |
| DG067 | `ProtocolNegotiationTests.test_a_known_header_version_still_works`<br/>`ProtocolNegotiationTests.test_no_header_at_all_still_works` | `self.assertEqual(self.rpc('tools/list', protocol='2025-06-18').status_code, 200)` | 1.3962 |
| DG068 | `ProtocolNegotiationTests.test_an_unknown_header_version_is_still_refused_on_other_methods`<br/>`TransportTests.test_an_unsupported_protocol_version_is_refused` | `self.assertEqual(response.status_code, 400) \| self.assertEqual(response.json()['error'], '` | 1.4261 |
| DG069 | `MetadataEditingTests.test_a_category_that_does_not_exist_is_refused`<br/>`MetadataEditingTests.test_a_setting_that_is_not_a_boolean_is_refused` | `[via call] self.assertEqual(response.status_code, 200, response.content) \| self.assertTrue` | 1.5502 |
| DG070 | `ListPublishedTests.test_a_malformed_date_is_refused`<br/>`ListPublishedTests.test_an_unknown_sort_is_refused` | `[via call] self.assertEqual(response.status_code, 200, response.content) \| self.assertTrue` | 3.6218 |

Recommendation: leave as they are unless a module is being edited for another reason. Merging negative-path
security tests into one parameterised test makes a failure report less specific; for `test_attachments`
(DG066) and `test_mcp` (DG067, DG068) the separate names are worth more than the saved lines.

## 7.4 Exact body duplicates (2 groups)

| Group | Members | Assertion | Cost s |
|---|---|---|---|
| DG001 | `ProviderSelectionTests.test_an_unknown_provider_is_an_error_not_a_silent_fallback`<br/>`ProviderSelectionTests.test_gemini_still_needs_a_model_and_a_key` | `self.assertRaises(ai.ProviderError)` | 0.0047 |
| DG002 | `PreparingTests.test_refused_while_albums_are_off_for_visitors`<br/>`PreparingTests.test_refused_while_publication_is_off` | `self.assertRaises(AlbumDisabled)` | 0.118 |

Checked by reading the source (VERIFIED): in both groups the two methods carry **different method-level
`@override_settings` decorators** (`OPAL_AI_PROVIDER="gemini"` with an empty model vs. an unknown provider;
`OPAL_GALLERY_ALBUMS_ENABLED=False` vs. `OPAL_MCP_PUBLICATION_ENABLED=False`). The bodies are identical because
the condition under test is entirely in the decorator. They are distinct tests; **no action**. They are kept
in the data file so the reasoning is on record.

## 7.5 What was not found, and what was not searched

* **No dead tests**: no skipped, disabled or unreachable test exists (VERIFIED).
* **No module-level duplication**: the `test_*_compat`, `*_hardening` and `*_final_review` modules look like
  repeats by name but are regression suites for distinct review findings; body hashing found no overlap between
  them and the modules they follow (VERIFIED for exact and literal-normalised identity).
* **Overlap between acceptance scenarios and lower-level tests** is intentional layering, not duplication: the
  77 system-level tests re-walk paths that component tests cover piecewise, through real consent and token
  exchange. They cost 63.6 s in total (INFERRED classification, MEASURED cost).
* **Semantic near-duplicates** (different code asserting the same behaviour) were **NOT MEASURED**. Finding
  them needs per-test coverage comparison at line granularity; the coverage-context data collected for this
  audit would support it, but the setUp-attribution limitation (16, L-04) makes the result unreliable for the
  fixture-heavy classes, so it was not attempted rather than reported with false confidence.

## 7.6 Redundant *work* as opposed to redundant tests

The larger redundancy in this suite is not duplicate tests but duplicate fixture construction, quantified in 05:

| Redundant work | Occurrences | Cost | Finding |
|---|---|---|---|
| Hashing the same three passwords for every `BatchTestCase` test | 512 tests | part of 467.9 s | FND-01, FND-03 |
| Building the same seeded site once per class | 40 + 32 + 31 + 10 class builds | 201.4 s | FND-04 |
| Rebuilding the site after every `TransactionTestCase` flush | 119 tests | part of 563.3 s | FND-06 |
| Encoding an identical synthetic JPEG | 7,091 encodes | 69.3 s | FND-16 |
| Re-running the full suite on a tree whose identical content already passed on the pull request | at least 3 deployment runs (identical tree hashes) | ≈30 min each | FND-22 (06) |
