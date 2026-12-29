# 04 — Dependency and traceability mapping

Data files: `data/test-dependencies.csv` (10,499 edges) and `data/test-traceability.csv` (2,090 rows, one
per test). Static relationships are VERIFIED from the AST; source files and database tables per test are
MEASURED (coverage contexts and executed SQL); functional areas are INFERRED from module and class.

## 4.1 Dependency edge list

| Relationship | Edges | Distinct targets | Meaning |
|---|---|---|---|
| `calls_helper` | 5,581 | 373 | test → shared helper function or method it calls |
| `member_of_class` | 2,090 | 317 | test → its class |
| `calls_mcp_tool` | 808 | 54 | test → MCP tool name it invokes |
| `class_overrides_setting` | 383 | 14 | class → setting overridden for the whole class |
| `inherits` | 360 | 29 | class → base class |
| `runs_setUp_of` | 351 | 102 | class → every class in its `setUp` chain |
| `overrides_setting` | 248 | 38 | test → setting overridden inside the test |
| `runs_setUpTestData_of` | 234 | 66 | class → every class in its `setUpTestData` chain |
| `setUp_calls_helper` | 204 | 52 | `setUp` → helper |
| `in_duplicate_group` | 182 | 70 | test → duplicate group (07) |
| `setUpTestData_calls_helper` | 53 | 8 | `setUpTestData` → helper |
| `runs_setUpClass_of` | 3 | 3 | class → custom `setUpClass` |
| `tearDown_calls_helper` | 2 | 2 | `tearDown` → helper |

### Highest fan-in nodes (a change here touches the most tests)

**Shared helpers called from test bodies**

| Helper | Calling tests |
|---|---|
| `core.test_visibility.photo` | 234 |
| `sitemcp.tests.test_mcp.McpTestCase.call` | 182 |
| `sitemcp.tests.test_batches.upload_file` | 157 |
| `sitemcp.tests.test_batches.BatchTestCase.add_item` | 137 |
| `core.test_albums.AlbumTestCase.approved` | 125 |
| `core.test_visibility.wagtail_image` | 115 |
| `core.test_albums.AlbumTestCase.make_album` | 109 |
| `sitecontent.tests.test_publication.Helpers.batch` | 108 |
| `sitecontent.tests.expansion_base.ExpansionMixin.batch` | 103 |
| `sitecontent.tests.expansion_base.entry` | 100 |
| `sitecontent.tests.test_publication.Helpers.prepare` | 93 |
| `sitemcp.tests.test_mcp.McpTestCase.structured` | 93 |

**`setUp` chains (classes whose `setUp` runs for other classes)**

| Class | Classes running its setUp |
|---|---|
| `sitemcp.tests.test_batches.BatchTestCase` | 69 |
| `sitemcp.tests.test_mcp.McpTestCase` | 44 |
| `core.test_albums.AlbumTestCase` | 33 |
| `sitemcp.tests.test_albums_mcp.AlbumMcpTestCase` | 29 |
| `sitemcp.tests.test_albums_acceptance.Scenario` | 20 |
| `sitemcp.tests.test_albums_compat.AlbumVisibilityTestCase` | 14 |
| `sitemcp.tests.test_publication.PublicationTestCase` | 11 |
| `sitemcp.tests.test_unpublication.UnpublicationTestCase` | 11 |

**`setUpTestData` chains**

| Class | Classes running its setUpTestData |
|---|---|
| `sitecontent.tests.base.ContentTestCase` | 51 |
| `sitemcp.tests.albums_base.AlbumsTestCase` | 44 |
| `core.test_albums.AlbumTestCase` | 33 |
| `sitecontent.tests.expansion_base.ExpansionTestCase` | 19 |
| `sitemcp.tests.test_albums_compat.AlbumVisibilityTestCase` | 14 |
| `core.test_brand_video.BrandVideoBase` | 7 |
| `sitecontent.tests.test_expansion_hardening.HardeningBase` | 6 |
| `core.tests.FieldGalleryPageTests` | 2 |

**Reading the fan-in (FND-08, VERIFIED).** Three roots carry most of the suite: `BatchTestCase` (512 tests),
`ContentTestCase` (342) and `core.test_albums.AlbumTestCase` (291), plus `AlbumsTestCase` (156). A fixture
optimisation made once in each of these four places reaches 1,301 tests (62 %). The same concentration is the
main regression risk of Phase 1: an error in one base class breaks hundreds of tests at once — which is also
what makes such an error impossible to miss.

## 4.2 Shared fixture dependencies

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

## 4.3 Traceability by functional area

One row per functional area; the per-test rows are in `data/test-traceability.csv`. "Source files" are the
application files most often executed by the area's test bodies (measured); "tables" counts distinct tables
named in SQL executed by the area's tests.

| Area | Functionality | Tests | P0 | Most-executed source files | Tables | Endpoints (most used) | MCP tools |
|---|---|---|---|---|---|---|---|
| F01 | Public website pages, navigation and design system | 143 | 0 | `core/indexing.py`, `core/templatetags/opal.py`, `core/middleware.py`, `core/i18n.py` | 40 | `/`, `/maintenance/`, `/ar/` | — |
| F02 | Search-engine indexing control (INDEXABLE_HOSTS, robots, canonical) | 21 | 21 | `core/indexing.py`, `core/context_processors.py`, `core/models.py`, `core/i18n.py` | 38 | `/`, `/sitemap.xml`, `/brands/carrier/` | — |
| F03 | Quote form and lead capture (validation, spam rules, Turnstile, n8n webhook) | 62 | 43 | `core/forms.py`, `core/i18n.py`, `core/middleware.py`, `core/indexing.py` | 46 | `/quote/`, `/`, `/?sent=1#contact` | — |
| F04 | Contact settings, working hours, WhatsApp/call click log | 91 | 12 | `core/models.py`, `core/middleware.py`, `core/indexing.py`, `sitecontent/middleware.py` | 47 | `/`, `/contact/`, `/brands/` | — |
| F05 | Analytics tags (GA4, Cloudflare) and their privacy limits | 17 | 0 | `core/i18n.py`, `core/models.py`, `core/templatetags/opal.py`, `core/context_processors.py` | 33 | `/`, `/ar/`, `/quote/` | — |
| F06 | Home-page brand video (rendering, editor switch, delivery endpoint) | 59 | 0 | `core/video.py`, `core/models.py`, `core/middleware.py`, `core/indexing.py` | 36 | `/`, `/video/`, `/video/{draft_only.pk}/{draft_only.filename}` | — |
| F07 | Gallery visibility rule and published-image immutability | 114 | 39 | `core/models.py`, `core/visibility.py`, `core/middleware.py`, `core/indexing.py` | 60 | `/gallery/`, `/`, `/ar/gallery/` | 2 |
| F08 | Gallery albums: models, rules, public album pages | 115 | 15 | `core/models.py`, `core/albums.py`, `core/visibility.py`, `core/i18n.py` | 33 | `/gallery/`, `/gallery/{query}`, `/ar` | — |
| F09 | Album editor in the Wagtail admin and the two gallery roles | 177 | 90 | `core/models.py`, `core/middleware.py`, `core/indexing.py`, `sitecontent/middleware.py` | 53 | `/admin/pages/`, `/edit/`, `/admin/snippets/choose/core/fieldphoto/?multiple=1` | — |
| F10 | Catalogue models, drafts and catalogue import | 32 | 2 | `catalog/importer.py`, `catalog/management/commands/import_catalogue.py`, `core/middleware.py`, `core/models.py` | 34 | `/brands/super-general/`, `/products/window/`, `/ar/brands/carrier/` | — |
| F11 | Photo batch upload pipeline, privacy confirmation, AI metadata, retention | 73 | 30 | `sitemcp/storage.py`, `sitemcp/models.py`, `core/middleware.py`, `sitemcp/views.py` | 24 | `sitemcp_upload_file`, `sitemcp_review`, `sitemcp_upload` | — |
| F12 | MCP endpoint transport and gallery tools | 62 | 19 | `sitemcp/server.py`, `core/middleware.py`, `core/indexing.py`, `sitecontent/middleware.py` | 19 | `/mcp`, `/admin/field-gallery/batch/`, `/.well-known/oauth-protected-resource` | 16 |
| F13 | OAuth 2.1 authorization server (discovery, registration, PKCE, tokens) | 63 | 63 | `sitemcp/oauth.py`, `core/middleware.py`, `core/indexing.py`, `sitecontent/middleware.py` | 17 | `/mcp`, `sitemcp_oauth_authorize`, `/mcp/token/` | 3 |
| F14 | MCP permissions and role boundaries for ordinary accounts | 32 | 32 | `sitemcp/oauth.py`, `core/middleware.py`, `core/indexing.py`, `sitecontent/middleware.py` | 22 | `/mcp`, `/mcp/token/`, `sitemcp_oauth_authorize` | 10 |
| F15 | Gallery publication (browser review page and MCP two-step publication) | 187 | 170 | `sitemcp/models.py`, `sitemcp/storage.py`, `core/middleware.py`, `sitemcp/oauth.py` | 43 | `sitemcp_review`, `/mcp`, `sitemcp_upload` | 7 |
| F16 | Gallery unpublication and published-gallery browsing over MCP | 111 | 111 | `sitemcp/unpublication.py`, `sitemcp/oauth.py`, `sitemcp/server.py`, `core/models.py` | 43 | `/mcp`, `/gallery/#gallery`, `/gallery/` | 7 |
| F17 | MCP direct attachment upload (experimental) | 40 | 14 | `sitemcp/server.py`, `sitemcp/tools.py`, `sitemcp/oauth.py`, `core/middleware.py` | 14 | `/mcp`, `/`, `/p.jpg` | 1 |
| F18 | Album management over MCP (service, tools, publication, compatibility) | 233 | 82 | `core/models.py`, `core/visibility.py`, `sitemcp/albums.py`, `core/albums.py` | 58 | `/mcp`, `sitemcp_upload_file`, `sitemcp_oauth_authorize` | 27 |
| F19 | Content MCP (proposals, audits, bulk publication, restoration) | 251 | 95 | `sitecontent/resources.py`, `sitecontent/permissions.py`, `sitecontent/proposals.py`, `sitecontent/registry.py` | 44 | `/`, `/mcp`, `sitemcp_oauth_authorize` | 16 |
| F20 | Content MCP catalogue expansion (new brand x category rows) | 153 | 63 | `sitecontent/permissions.py`, `sitecontent/expansion.py`, `sitecontent/proposals.py`, `sitecontent/formatting.py` | 43 | `/`, `/mcp`, `sitemcp_oauth_authorize` | 14 |
| F21 | Schema and data migrations on populated databases | 54 | 54 | `core/models.py`, `core/management/commands/seed_site.py`, `core/visibility.py`, `core/management/commands/resend_unnotified_leads.py` | 52 | `/`, `/ar/products/vrf/` | — |

## 4.4 Workflow maps

Each diagram shows the production path and, with dotted arrows, the test modules that exercise each step.

### Authentication and authorization

```mermaid
flowchart TB
  subgraph Flow["Production code path under test"]
    REG["/mcp/register/<br/>dynamic client registration"] --> AUTHZ["consent page<br/>(signed-in Wagtail user, scopes ticked)"]
    AUTHZ --> CODE["authorization code<br/>PKCE S256, single use, expires"]
    CODE --> TOK["/mcp/token/<br/>access + refresh, audience = SITE_BASE_URL/mcp, rotation"]
    TOK --> EP["POST /mcp<br/>Bearer → oauth.authenticate()"]
    EP --> SC{"token.has_scope?"}
    SC --> FL{"feature flag on?<br/>OPAL_MCP_*_ENABLED"}
    FL --> PM{"Django / Wagtail permission<br/>user.has_perm, collection, page"}
    PM --> OBJ{"object belongs to caller?<br/>batch, request, proposal"}
    OBJ --> TOOL[tool executes]
  end
  T1["sitemcp.tests.test_oauth · 63<br/>discovery, registration, PKCE, audience, rotation"] -.-> REG & CODE & TOK
  T2["sitemcp.tests.test_mcp · 62<br/>transport, 401/403, scopes"] -.-> EP & SC
  T3["sitemcp.tests.test_permissions · 32<br/>ordinary accounts, no superuser"] -.-> PM & OBJ
  T4["sitecontent.tests.test_mcp · 35<br/>flag, scopes, roles, consent, old tokens"] -.-> SC & FL & PM
  T5["*_acceptance modules · 53<br/>real consent + token exchange end to end"] -.-> AUTHZ & TOK & TOOL
```

### Gallery MCP

```mermaid
flowchart LR
  CB[opal_gallery_create_batch] --> UP["upload page (browser)<br/>privacy confirmation box"]
  UP --> ITEM[(PhotoBatchItem<br/>private file under DATA_DIR/private/batches)]
  CB --> ATT["opal_gallery_upload_attachment<br/>(flag, host allow-list, SSRF checks)"] --> ITEM
  ITEM --> MD["opal_gallery_update_metadata<br/>bulk_update_metadata (version check)"]
  MD --> PREP["opal_gallery_prepare_publication<br/>PublicationRequest: ids, file hashes, text fingerprints, expiry"]
  PREP --> PUB["opal_gallery_publish<br/>confirmation_reference, single use, row lock"]
  MD --> REV["review page (browser) two-step approve"]
  PUB & REV --> FP[(FieldPhoto + PublicationRecord audit row)]
  FP --> LP[opal_gallery_list_published / get_published_preview]
  LP --> PU[opal_gallery_prepare_unpublication] --> UN[opal_gallery_unpublish]
  subgraph Tests
    A["test_batches 46 · test_ai_and_commands 27"]
    B["test_attachments 40"]
    C["test_publication 84 · test_review_findings 103"]
    D["test_unpublication 111"]
    E["test_visibility_compat 19 · core.test_visibility 50"]
  end
  A -.-> UP & ITEM & MD
  B -.-> ATT
  C -.-> PREP & PUB & REV
  D -.-> LP & PU & UN
  E -.-> FP
```

### Album management

```mermaid
flowchart TB
  subgraph Model["core: album = placement, never an asset"]
    AP[(GalleryAlbumPage<br/>Wagtail page, drafts + revisions)] --> AI[(GalleryAlbumItem<br/>photo, sort_order, is_cover)]
    AI --> PH[(FieldPhoto<br/>approved_for_publication, show_in_feed, archived_at)]
    VIS["core.visibility<br/>album_is_public = flag on ∧ live ∧ no view restriction ∧ has eligible items"]
  end
  subgraph Admin["Wagtail admin"]
    ED[album editor, chooser, bulk upload]
    ROLES["gallery_permissions command<br/>Gallery editors / Gallery publishers"]
  end
  subgraph MCP["sitemcp album tools (OPAL_MCP_ALBUMS_ENABLED)"]
    L[list_albums / get_album] --> W[create_album / update_album / add_album_photos / remove / reorder / set_cover<br/>album_version optimistic check]
    W --> PP[prepare_album_publication<br/>approve_photo_ids] --> PA[publish_album]
    W --> PUP[prepare_album_unpublication] --> UA[unpublish_album]
  end
  ED & W --> AP
  PA & UA --> VIS
  T1["core.test_albums · 117"] -.-> Model
  T2["core.test_album_admin · 177"] -.-> Admin
  T3["test_albums_service 43 · test_albums_mcp 30"] -.-> L & W
  T4["test_album_publication 35"] -.-> PP & PA & PUP & UA
  T5["test_albums_compat 71 · test_albums_final_review 33"] -.-> VIS
  T6["test_albums_acceptance · 21 (15 business scenarios)"] -.-> MCP
```

### Content MCP

```mermaid
flowchart LR
  R["read: opal_content_list / get / catalogue_matrix / audit / validate<br/>scope content:read + sitecontent.view_content"]
  B[opal_content_create_batch] --> P["opal_content_propose_changes<br/>add_supply (expansion flag + content:expand)"]
  P --> SRC[opal_content_record_source<br/>evidence, pending-source privacy]
  P & SRC --> PR["opal_content_prepare_publication<br/>confirmation bound to changes + evidence"]
  PR --> PB["opal_content_publish<br/>policy bulk_publishing only, forbidden terms,<br/>field-level isolation, draft preservation, atomic"]
  PB --> OP[(ContentOperation / ContentChange<br/>history)]
  OP --> RS[opal_content_prepare_restoration → opal_content_restore]
  ADM["Wagtail admin edits<br/>ContentMcpAdminMiddleware / admin_guard"] <-->|"races, stale versions"| PB
  subgraph Tests["sitecontent.tests · 412"]
    T1["test_mcp 35 · test_formatting_audit 23"]
    T2["test_publication 64 · test_hardening 54"]
    T3["test_transactions 7 · test_admin_concurrency 9 · test_final_concurrency 31"]
    T4["test_expansion 87 · _hardening 35 · _concurrency 12 · _hardening_concurrency 9"]
    T5["test_acceptance 25 · test_expansion_acceptance 7 · multiagent 1"]
    T6["test_performance 3 · test_expansion_performance 2 · test_migrations 8"]
  end
  T1 -.-> R
  T2 -.-> PR & PB & OP
  T3 -.-> ADM
  T4 -.-> P & SRC
  T5 -.-> B & PB & RS
```

### Publication and unpublication (two-step confirmation shared by gallery, albums and content)

```mermaid
stateDiagram-v2
  [*] --> Draft: upload / propose / edit (nothing public)
  Draft --> Prepared: prepare_* (summary shown to the person)
  note right of Prepared
    Bound to: item ids, file hashes, text fingerprints,
    user, OAuth client, expiry (OPAL_MCP_PUBLICATION_REQUEST_MINUTES)
  end note
  Prepared --> Refused: expired · fingerprint changed · wrong user · wrong reference · flag off · permission gone
  Prepared --> Consumed: publish / unpublish with confirmation_reference (row lock, single use)
  Consumed --> Consumed: retry → idempotent replay of stored result
  Consumed --> Public: FieldPhoto approved / album live / content revision published + audit record
  Public --> Prepared: prepare_unpublication / prepare_restoration
  Refused --> [*]
```

## 4.5 Coverage of MCP tools, scopes and flags by tests (VERIFIED, static)

* **54 distinct MCP tool names** are invoked by name from
  808 test→tool edges. The most exercised are `opal_gallery_prepare_unpublication` (60 tests),
  `opal_gallery_prepare_publication` (51), `opal_gallery_unpublish` (47), `opal_gallery_upload_attachment` (39),
  `opal_gallery_list_published` (37) and `opal_gallery_publish` (37). Tools reached by three or fewer named
  tests — `opal_content_restore` (3), `opal_content_validate` (3), `opal_gallery_set_album_cover` (3),
  `opal_content_list` (2), `opal_content_get_history` (2), `opal_gallery_reorder_album_photos` (1) — are also
  covered indirectly through the service-level tests (08), but are the thinnest by name.
* **Scopes** named in tests: `gallery:read/write/publish/unpublish/feed`, `albums:read/write/publish/unpublish`,
  `content:read/write/publish/expand/restore`. Every scope the server defines appears in at least one refusal
  test (INFERRED from names; confirmed for the mutated checks in 08 §8.4).
* **Feature flags** overridden per test or class: `OPAL_MCP_UNPUBLICATION_ENABLED` (48 tests),
  `OPAL_GALLERY_ALBUMS_ENABLED`, `OPAL_MCP_PUBLICATION_ENABLED`, `OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED`,
  `OPAL_MCP_ALBUMS_ENABLED`, `OPAL_MCP_CONTENT_ENABLED`, `OPAL_MCP_IMAGE_PREVIEW_ENABLED`, and
  `INDEXABLE_HOSTS` (10 classes or tests).

## 4.6 Source files by number of tests that execute them (MEASURED)

Coverage contexts attribute lines to the test *function*; code run only in `setUp`/`setUpTestData` is not
attributed (limitation L-04 in 16), so these counts are lower bounds.

| Source file | Statements | Stmt % | Branch % | Tests executing it | Areas |
|---|---|---|---|---|---|
| `core/models.py` | 898 | 97.9 | 94.7 | 1155 | 21 |
| `core/indexing.py` | 21 | 85.7 | 75.0 | 1053 | 20 |
| `core/middleware.py` | 18 | 100.0 | 100.0 | 1053 | 20 |
| `sitecontent/middleware.py` | 27 | 92.6 | 100.0 | 1053 | 20 |
| `sitemcp/oauth.py` | 177 | 99.4 | 96.2 | 728 | 18 |
| `core/visibility.py` | 95 | 96.8 | 96.2 | 660 | 16 |
| `sitemcp/views.py` | 259 | 87.6 | 79.6 | 602 | 17 |
| `core/albums.py` | 136 | 93.4 | 88.6 | 511 | 15 |
| `core/permissions.py` | 28 | 82.1 | 37.5 | 488 | 17 |
| `catalog/models.py` | 98 | 99.0 |  | 482 | 14 |
| `core/templatetags/opal.py` | 187 | 97.9 | 92.3 | 478 | 14 |
| `sitecontent/permissions.py` | 96 | 97.9 | 91.7 | 443 | 8 |
| `sitemcp/publication.py` | 170 | 94.7 | 90.9 | 442 | 9 |
| `core/i18n.py` | 19 | 100.0 | 100.0 | 436 | 14 |
| `sitemcp/server.py` | 140 | 94.3 | 87.5 | 425 | 9 |

Files executed by the fewest test bodies:

| Source file | Statements | Stmt % | Branch % | Tests executing it |
|---|---|---|---|---|
| `sitemcp/management/commands/process_photo_batches.py` | 52 | 98.1 | 91.7 | 13 |
| `core/panels.py` | 12 | 100.0 |  | 9 |
| `core/image_protection.py` | 15 | 93.3 | 100.0 | 6 |
| `sitemcp/management/commands/cleanup_photo_batches.py` | 29 | 100.0 | 90.0 | 6 |
| `core/management/commands/resend_unnotified_leads.py` | 13 | 100.0 | 100.0 | 5 |
| `sitecontent/management/commands/content_permissions.py` | 55 | 96.4 | 96.4 | 4 |
| `sitecontent/validation.py` | 38 | 97.4 | 87.5 | 4 |
| `catalog/wagtail_hooks.py` | 21 | 100.0 |  | 0 |
| `opal/settings.py` | 89 | 94.4 | 50.0 | 0 |
| `opal/urls.py` | 12 | 100.0 |  | 0 |

**FND-09 (MEASURED).** `core/models.py`, `core/middleware.py`, `core/indexing.py` and `sitecontent/middleware.py` are executed by
1,050–1,155 test bodies each: any behavioural change there is detected by a very large part of the suite, and any attempt
to select tests by changed path would select nearly everything for those files. Path-based test selection is
therefore only useful for leaf modules (see R-18 in 13).
