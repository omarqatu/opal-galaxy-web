# Content MCP — catalogue expansion (P4.1)

Catalogue expansion lets an authorised person, working through an AI client (Claude, ChatGPT),
**add an existing brand to an existing product category** on the website: discover which
brand-category relationships are missing, propose new ones with structured models and
specifications, record evidence before the entry exists, review, publish selected entries with
one explicit confirmation, audit, and see the history. It extends [Content MCP](content-mcp.md)
and reuses its batches, evidence, Policy 2 confirmation, publication engine, audit and
restoration. It adds no new transport, OAuth server, REST API or confirmation mechanism.

**Off by default.** `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=0`. It also needs
`OPAL_MCP_CONTENT_ENABLED=1`. Merging this changes nothing on any running site.

**Out of scope (never possible through MCP):** creating or deleting a brand or a product category,
deleting a catalogue entry, moving an entry to another category or brand, renaming slugs, URLs,
navigation, ordering of brands or categories, templates, images, contact details, fetching
external documents, autonomous publication.

Acceptance checklist: [content-mcp-catalogue-expansion-acceptance.md](content-mcp-catalogue-expansion-acceptance.md).

---

## 1. Business meaning (read this first)

A catalogue entry (`Supply`) says on the public website: *"Opal Galaxy lists this brand in this
product category"*. Adding one is a **commercial catalogue decision**, not a formatting fix.

* A **missing** relationship (`not_associated`) only means the website does not list the brand in
  that category. It is **not** evidence that the manufacturer makes such a product for the UAE,
  nor that Opal Galaxy supplies it. The tools never imply commercial availability; every missing
  cell carries `commercial_availability: not_verified` and `requires_commercial_confirmation`.
* Evidence (a manufacturer catalogue) supports the **technical** claims of an entry (series,
  models, capacities, refrigerants). It does not by itself make the relationship commercially
  right for Opal Galaxy.
* The person confirming a publication confirms both: the summary's section **B — new commercial
  relationships** states that confirming it adds the brand to the category on the public site.
  There is one explicit confirmation for the whole selection (Policy 2), not one per entry.

Relationship terms used by the tools:

| Term | Meaning |
|---|---|
| `not_associated` | No entry for this brand in this live category. |
| `existing` | A live entry exists (resource id `supply:<category>/<brand>`). |
| `proposed` | A creation proposal is active in a batch (yours; publishers see everyone's). |
| `already_exists` | Returned when a creation is asked for an existing entry: update it instead. |
| `requires_commercial_confirmation` | Always true for a new relationship. |

---

## 2. Discovery — `opal_content_catalogue_matrix`

Read-only, scope `content:read`, role *Content viewers* or higher. Works with the expansion flag
off (proposing is then reported as unavailable).

Arguments: `brand` (slug), `category` (slug), `relationship` = `all` | `existing` | `missing` |
`proposed`, `page`, `page_size` (≤ 100).

* Only **live** categories and existing brands; unpublished categories never appear.
* Each cell: `category`, `brand`, `relationship`, `resource_id` (existing) or
  `proposed_resource_id` (missing), `publicly_visible`, `public_locations`, `proposal_status`,
  `proposals` (visible ones), `can_propose`, `commercial_availability`,
  `requires_commercial_confirmation`.
* Totals: `total`, `existing_count`, `missing_count`, `proposed_count`; `has_more` for paging.
* **Privacy:** viewers and editors see only their own proposals; publishers and restorers see
  everyone's (as for batches).
* **No Cartesian product in memory:** one SQL statement (categories CROSS JOIN brands LEFT JOIN
  entries, with `COUNT(*) FILTER` totals and `LIMIT/OFFSET`) plus a constant number of lookups
  for the visible page. Measured: 7 queries for 35, 300 and 1,200 cells alike (section 12).

---

## 3. Creation workflow

```
matrix ─► validate_only ─► record_source (pending target) ─► add_supply ─► review
       ─► prepare_publication (summary A–E) ─► person says yes ─► publish ─► audit
```

1. **Discover** with the matrix.
2. **Validate** with `opal_content_add_supply` and `validate_only: true` (no batch needed):
   compiled values, formatting issues, expected English/Arabic rendering, public locations after
   publication. Nothing is stored.
3. **Record evidence** for the cell with `opal_content_record_source` and
   `resource_id: "supply:<category>/<brand>"` **even though the entry does not exist yet**
   (section 5).
4. **Propose** with `opal_content_add_supply` (`batch_id`, `entries` ≤ 50). Per-entry results:
   `proposed`, `replaced`, `unchanged`, `already_exists`, `rejected` (with the reason). One
   invalid entry never affects another. Nothing public changes; no `Supply` row, no revision, no
   draft is created.
5. **Review** with `opal_content_review_batch`: creations show `new_commercial_relationship`,
   `relationship_now` and `stale` (true if the relationship appeared meanwhile).
6. **Prepare** with `opal_content_prepare_publication` (publisher with expansion authority). It can
   be selective: `include_change_ids`, `exclude_change_ids`, `exclude_brands`,
   `exclude_categories`.
7. **Read back** the summary and ask plainly. **Publish** with `operation_id` and
   `confirmation_reference` only.
8. **Audit** with `opal_content_audit(operation_id=…)`.

### Entry fields

`category`, `brand` (slugs of existing live category / existing brand), then either
`models_text` **or** `model_groups` (`[{heading, items}]`; the first group may have an empty
heading, later ones need one), optional `specs` **or** `specification_rows`, `pending`,
`nominal_tons_min`, `nominal_tons_max`, `source`, `source_type`, `source_ids`, `rationale`,
`commercial_note`. One entry per category and brand per call. Anything else (slug, sort order, id, …) is refused. The formatting contract is exactly that of
updates ([content-mcp.md §5](content-mcp.md)): ` · ` separator, `Heading: ` groups, one
specification per line, BTU rows highlighted, LTR English blocks on Arabic pages, no HTML,
manufacturer spelling preserved, forbidden terms refused without echo.

---

## 4. Identity

### Pending proposal identity

Before publication there is no `Supply` row and no database id. A proposal is identified by:

* `proposal_id` / `change_id` — the `ContentChange` UUID;
* `target_key` — `"productcategory:<pk>/brand:<pk>"`, the stable identity of the cell (never slugs, so a
  later slug rename cannot redirect it);
* `proposed_resource_id` — `supply:<category>/<brand>`, for people and tools.

The database allows **one active creation proposal per cell per batch** (partial unique
constraint `one_active_creation_per_cell_per_batch`). A second proposal for the same cell in the
same batch replaces the first (`replaced`); an identical one is `unchanged`. Evidence links of a
replaced proposal are **not** carried over silently: the result warns and names the sources to
link again.

### Final permanent identity

At publication the new row receives its database id, and the result's `created` list maps
`change_id` → `supply_id` → `resource_id`. The mapping is made by **category + brand** (the
row's unique identity), never by the order the database handed out ids; then the server re-reads
the row and verifies its category, brand, that it is the only row for the cell, and that every
value equals the approved one (otherwise nothing is published).

---

## 5. Evidence before creation

* `opal_content_record_source` accepts `supply:<category>/<brand>` for a live category and an
  existing brand with no entry yet ("pending target"). It needs the expansion authority (flag,
  `expand_catalogue`, `content:expand` on the token). The source stores the category and the
  brand (new nullable FKs) and no entry. **No placeholder `Supply` row is ever created.**
* Sources must match the cell: a source recorded for another brand, another category, or an
  existing entry never counts for a creation (refused at `add_supply`, at linking, at
  `record_source` with `change_ids`), and a pending-cell source never counts for another
  entry's update.
* `applies_to_field` keeps working: a field-specific source counts only for that field. Claims
  needing evidence: `models_text` always; `specs` when shown (not pending); each tonnage bound
  that is set. `pending: true` never waives evidence for the models.
* Every claim needs a linked `verified` or `partially_verified` source of the cell.
  `partially_verified` is publishable but flagged (summary section D). `requires_confirmation`
  and `superseded` sources do not count (a claim resting only on them is unpublishable); a linked
  `conflicting` source blocks the creation.
* **Explicit association.** Only the sources explicitly linked to the published proposal are
  evidence for it, are part of what its confirmation binds, and are pointed at the new row (in
  the publication transaction). Research recorded for the same category and brand that nobody
  linked — another editor's, or the same editor's unselected notes — is not published, is not
  attributed to the publication, does not invalidate its confirmation, and stays pending and
  private. Several people and agents can therefore research one combination independently.
  Once linked, a source loses its pending-cell identity, so it never turns back into research if
  the entry is later deleted (it becomes historical and is never evidence again). A rolled-back
  publication leaves every source as it was. Attribution, the link to the original proposal and
  the supersession history are preserved.
* **Research left behind is kept and reusable.** After someone else's proposal created the
  entry, its recorder (and publishers) still find their pending research under the entry's
  resource id (`opal_content_get_sources`, `evidence_kind: "pending"`). The recorder can cite it
  deliberately for an ordinary update of that entry (`source_ids` of
  `opal_content_propose_changes`, or `opal_content_review_batch` linking); when that update is
  published, the cited research moves into the entry's evidence. Nothing is deleted.

### Who may see and use a source (`sitecontent/evidence_access.py`, one policy)

| Kind | Read (`get_sources`, summaries) | Cite as evidence / supersede |
|---|---|---|
| `entry` — linked to an existing entry | every content viewer (people and connection shown to publishers, restorers and the recorder), as since Content MCP v1 | anyone who may propose, for that entry |
| `pending` — research for a proposed relationship | its recorder and content publishers only | its recorder and content publishers only |
| `historical` — its entry was deleted | its recorder, publishers, restorers (audit) | nobody (never evidence) |

Every path asks the same module: `get_sources` by `resource_id` and by `change_id` (a change in a
batch the person may not open reads as not found), `record_source` (`supersedes`, `change_ids`),
`propose_changes` / `review_batch` / `add_supply` `source_ids`, and the source references in
batch, proposal and review summaries. A source somebody may not see or use is reported exactly
like one that does not exist (same message and error class): a reference is not a key. Restoring
permission alone does **not** open pending research (restoration never needs it). Ownership is
the Django account: two OAuth connections of one account are one editorial identity; two
accounts are isolated from each other. Permissions are read per call, so revoking a role takes
effect on the next call.

### Evidence concurrency (investigated and fixed)

**Execution race:** a source could be superseded (or re-pointed) after an execution checked the
evidence and before it committed. **Fix:** an execution locks its boundaries (the category rows)
and then every source linked to its changes `FOR UPDATE` in primary-key order, **before** it
checks anything.

**Preparation race (review round 2):** a preparation checked eligibility on the sources it had
loaded, and read the evidence for the confirmation fingerprint a moment later; a supersession in
between bound the confirmation to evidence that never passed the check, and the execution, which
compared only fingerprints, would then publish it. Reproduced by a regression test before the
fix. **Fix:** inside the preparation's transaction, after the batch and earlier-confirmation
locks, the linked sources are locked, eligibility (and the verified / partially verified basis)
is checked again on those locked rows, and the fingerprint is read from the same rows — one
snapshot. A change in between refuses the preparation ("Nothing was prepared") and retires the
earlier confirmation. **And** every execution re-validates eligibility on its locked evidence
independently of the fingerprint: a matching fingerprint proves nothing changed, not that the
evidence is sufficient.

Lock order everywhere: batch → operation(s) → boundaries → sources by pk. Preparations take
batch → operations → sources; the admin form takes category → sources (Django nulling a deleted
row's sources); `record_source` takes [batch, when linking] → category → the superseded source.
No path acquires them in another order, so no lock cycle exists; nothing is locked across
categories, users or batches that the operation does not touch, and no transaction stays open
while waiting for a person. Recording a pending-cell source locks the category row and re-checks
that the entry still does not exist (if it does, the source is recorded against the entry).
Verified with real PostgreSQL concurrency tests and mutation checks (section 11).

---

## 6. Publication

* Through the parent `ProductCategory` Wagtail revision boundary, exactly like an update: under
  the category's row lock, the revision is built from the **live** content plus the approved
  rows, saved and published; a pre-existing draft is rebased (kept unpublished, with the new row
  added under its real id); a digest check proves no unselected content changed.
* Refused, with nothing changed: a draft of that category that already adds the same brand
  (`draft_same_relationship`); a scheduled revision; the relationship created meanwhile in the
  admin or by another publication (`already_exists` — never created twice, the existing entry
  never overwritten); any change after preparation (proposal replaced or withdrawn, live value,
  draft, evidence, authority).
* Existing entries keep their ids, brands, categories, order and text; FAQ creation is unchanged.
* The category's `capacity_range` is never changed by adding a brand; the summary reminds the
  person to check it, and the audit reports it as an editorial finding.

### The summary (calculated, never templated)

`summary["catalogue"]` appears whenever catalogue entries are involved:

* `human_readable` — e.g. *"2 existing catalogue entries will be updated. 4 new brand-category
  relationships will be created. 4 catalogue categories will contain new brands. No existing
  catalogue entry will be deleted."* Every number is computed from the included selection.
* `A_existing_catalogue_updates` — entries and field changes.
* `B_new_commercial_relationships` — count, categories receiving new brands, each relationship
  with models, specifications, sources, evidence status, public locations and
  `commercial_availability: requires_commercial_confirmation`; `confirmation_meaning`.
* `C_excluded` — every excluded item with its reason and code.
* `D_unverified_or_conflicting` — excluded for evidence, and included on partial evidence.
* `E_pending_specification_states` — entries that will show "confirmed on the quote".
* `deletions: 0` and `restrictions` (e.g. creations excluded because this account or connection
  lacks expansion authority).

---

## 7. Duplicates and idempotency

| Situation | Result |
|---|---|
| Creation asked for an existing entry | `already_exists` with its `resource_id`; nothing stored |
| Same cell twice in one batch | one active proposal (`replaced` / `unchanged`); enforced by the database |
| Same cell in two batches, both published | the first creates the row; the second is refused (`already_exists`), nothing overwritten |
| Relationship created in the admin after preparation | execution refused; review marks the proposal `stale` |
| Same execution called twice (lost response) | `idempotent_replay` with the same `created` mapping; no second row, revision or audit item |

---

## 8. Restoration

Restoration never deletes a catalogue entry. Items that **created** a relationship are reported
as `not_restorable` with an explicit reason and listed in
`restoration_scope.non_restorable_creations`; a restoration that leaves them out never claims to
be complete. A creation-only operation cannot be restored at all ("Nothing can be restored…").
Ordinary updates in the same operation restore normally, and later edits of a created entry are
ordinary updates and restore normally. To remove an entry, use the Wagtail admin.

---

## 9. Permissions, OAuth scope and flag

Three independent layers, all re-checked at execution:

| Layer | What | Where |
|---|---|---|
| Flag | `OPAL_MCP_CONTENT_ENABLED=1` **and** `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=1` | environment |
| Django permission | `sitecontent.expand_catalogue` (group *Catalogue expanders*), plus the existing content role | named accounts |
| OAuth scope | `content:expand` — consent-only, its own box on the consent page | the connection |

* Proposing a creation or recording a pending-cell source: flag + `expand_catalogue` +
  `propose_content` + scope.
* Publishing a creation: the above + `publish_content` + the native category permissions.
* **Re-checked at execution.** If the flag was turned off, the permission revoked, or the token
  lacks the scope, a prepared creation is refused (the operation stays prepared; nothing
  changes). A generic publish path never lets a creation "ride along": a preparation by an
  account or connection without expansion authority excludes creations with code
  `expansion_not_authorised` and says so in `restrictions`, and its ordinary updates can still
  be published.
* The consent page offers the *Adding brands to product categories* box only to accounts holding
  the role, only with the flag on, and only together with the content box. Asking for the scope
  is not consenting to it. Tokens issued before this change never gain it: an **old connector
  keeps its existing behaviour** (no `opal_content_add_supply`, ordinary updates work).
* `python manage.py content_permissions` (dry run by default; `--apply` to write) creates the
  *Catalogue expanders* group with only `sitecontent.expand_catalogue`. It never adds a user to
  any group and never grants the permission to the other content groups.

| Flag state | Behaviour |
|---|---|
| Expansion off | `opal_content_add_supply` hidden and refused; `create` not advertised for supply; pending-cell sources refused; prepared creations refused at execution and excluded at preparation; the matrix still works (read-only). |
| Content off | everything content-related off, expansion included. |

---

## 10. Data model (`sitecontent` 0002, additive)

* `ContentChange.target_key` (`varchar(80)`, default `""`) + index `(target_key, status)` + the
  partial unique constraint above.
* `TechnicalSource.category` and `.brand` — nullable FKs, `ON DELETE SET NULL`, no reverse
  accessor.
* Permission `sitecontent.expand_catalogue` on `ContentOperation`.

Existing rows get the defaults (`""`, `NULL`); no data is rewritten. Reversing drops the columns:
pending-cell sources keep their `category_slug`/`brand_slug` text but lose the FK link, and
creation proposals lose their `target_key`. Tested forward and reverse with data on PostgreSQL 17.

---

## 11. Concurrency (real PostgreSQL connections)

`sitecontent/tests/test_expansion_concurrency.py` (TransactionTestCase, one connection per
thread, bounded waits): simultaneous proposals of one cell in one batch (one active), simultaneous
preparations (one confirmation), simultaneous executions (one row, one replay), two users and two
batches publishing the same cell (one row, the other refused), a direct-API admin revision
during a publication (never two rows; the admin edit **form** is refused when stale),
withdrawal racing publication, source supersession racing publication (creation and ordinary
update), supersession before the evidence lock (publication refused), pending-cell source during
creation (refused, never left unlinked), and linking evidence during publication.

`sitecontent/tests/test_expansion_hardening_concurrency.py` (review round 2): supersession after
a preparation's check and before its lock (preparation refused); a conflicting source linked in
that window (refused); withdrawal during preparation (refused); supersession and linking while a
preparation holds the evidence (they wait; the confirmation then refuses at execution); the
window between the re-check and the fingerprint; a mixed batch (update + creation) whose
evidence changes after preparation (nothing published); supersession during execution (waits,
never publishes on superseded evidence); two batches publishing one relationship (one row, only
the winner's linked evidence attached, the loser's kept as their research).

Mutation checks (each guard disabled in turn; every one made a test fail): category lock in
`record_source`; boundary-before-sources lock order; identity by brand (vs sorted ids);
execution-time expansion re-check; preparation exclusion; `already_exists`;
`draft_same_relationship`; pending-cell evidence privacy; linking evidence to another editor's
proposal. The execution's evidence lock and `record_source`'s category lock each close the
execution supersession race on their own (two independent guards): removing either alone keeps
the race closed, removing both makes the race tests fail.

Round 2 (results in PR #67): `change_id` path without batch visibility; the
central read filter; citing another editor's research; superseding it; restorers reading
pending research; unfiltered summary references; the preparation re-check; the execution
re-validation; the preparation lock together with the execution re-validation (each alone is
covered by the other: defence in depth); cell-wide linking restored; reused research not moved
into the entry; `add_supply` echoing references the caller may not read; the `supersedes` reference of entry evidence exposing private research; pending research cited for a non-catalogue change. Every mutant made a test fail.

Known residual: an operation's failure text and exclusion reasons (visible to its author, publishers and restorers) can name the reference, never the content, of a source linked to the failed change.

---

## 12. Measured query counts (PostgreSQL 17, test suite)

| Call | 5×5 (35 cells) | 20×15 (300 cells) | 40×30 (1,200 cells) |
|---|---|---|---|
| matrix, all | 7 | 7 | 7 |
| matrix, missing | 6 | 6 | 6 |
| matrix, one brand | 8 | 8 | 8 |
| matrix, one category | 8 | 8 | 8 |

| Creations | add_supply | prepare | execute |
|---|---|---|---|
| 1 (small catalogue) | 15 | 31 | 73 |
| 5 (small catalogue) | 59 | 47 | 122 |
| 5 (large catalogue) | 59 | 47 | 144 |
| 15 (large catalogue) | 169 | 87 | 267 |

Round 2 added a constant 4 queries to each preparation (the evidence lock, the re-check and the
fingerprint read from the locked rows) and made executions cheaper (linking approved evidence is
batched: one query for every link of the operation plus one update per entry, instead of three
queries per creation).

| Evidence access (3 or 30 sources, several people) | queries |
|---|---|
| `get_sources` by resource id (editor / publisher) | 9 / 9 |
| `get_sources` by change id | 3 |
| authorising `source_ids` | 1 |
| `review_batch` (publisher) | 8 |

The access policy is a query filter, never a per-row check; these counts are asserted equal for
3 and 30 sources (`EvidenceAccessQueryCountTests`).

`add_supply` and `prepare` do not depend on the catalogue size. `execute` grows only with the rows
of the category being published (Wagtail's `with_content_json` and `revision.publish` load and
write each row of that category, about 4 queries per row, as for any update or admin publication),
never with the rest of the catalogue.

---

## 13. Deployment, rollback, reconnection

1. Merge and deploy as usual (Actions → Run workflow). Migration `sitecontent 0002` runs; the flag
   is off; nothing is visible.
2. On **staging** only, when Omar decides: `python manage.py content_permissions` (read the dry
   run), then `--apply`; add named test accounts to *Catalogue expanders* by hand.
3. Set `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=1` (with `OPAL_MCP_CONTENT_ENABLED=1`) on staging.
4. **Reconnect** the connector in Claude / ChatGPT and tick *Adding brands to product categories*
   on the consent page; old connections never gain `content:expand`.
5. Run the acceptance checklist with fictional or agreed test data.
6. **Rollback:** set `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=0` (immediate; read at request time).
   Created entries stay published — remove them in the Wagtail admin if needed (restoration never
   deletes). Reversing migration 0002 is possible (section 10) but not needed to switch off.

---

## 14. Example conversations (Arabic, illustrative)

The models below are placeholders: an agent copies models exactly from the catalogue it read and
never invents them.

> **المستخدم:** اعرض جميع منتجات دايكن الموجودة في الموقع.
> **المساعد:** (`opal_content_catalogue_matrix` مع `brand=daikin` و`relationship=existing`)
> تظهر دايكن حاليًا في الفئات التالية: … لكل فئة أعرض السلاسل والموديلات المنشورة ومصادرها.

> **المستخدم:** ما هي فئات المنتجات الموجودة في أوبال وغير المرتبطة بدايكن؟
> **المساعد:** (`relationship=missing`) هناك خمس فئات منشورة لا تُدرج فيها دايكن: … تنبيه: عدم
> الارتباط يعني فقط أن الموقع لا يُدرج دايكن في هذه الفئات، ولا يدل على أن الشركة المصنّعة توفّر
> هذه المنتجات في الإمارات ولا على أن أوبال تورّدها؛ فإضافتها قرار تجاري يعود إليكم.

> **المستخدم:** راجع الكتالوج الرسمي للإمارات وجهّز المنتجات الناقصة.
> **المساعد:** لا أستطيع جلب الكتالوج بنفسي؛ أرجو إرفاقه. (بعد الإرفاق) قرأت الصفحات 4–9. سجّلت
> المصدر لكل فئة (`opal_content_record_source` على `supply:<الفئة>/daikin`) وتحققت من الصيغة
> (`validate_only`). الموديلات كما وردت حرفيًا: <الموديلات كما في الكتالوج>. لم يُنشر شيء.

> **المستخدم:** أضف كاسيت وVRV إلى الدفعة دون نشر.
> **المساعد:** (`opal_content_add_supply`) أُضيف المقترحان إلى الدفعة بالحالة «مقترح»: كاسيت
> (`supply:cassette/daikin`) وVRV (`supply:vrv/daikin`). لم يتغير شيء في الموقع.

> **المستخدم:** اعرض الموديلات والمواصفات والمصادر قبل النشر.
> **المساعد:** (`opal_content_prepare_publication`) «سيُحدَّث 0 من الإدخالات الحالية. ستُنشأ علاقتان
> جديدتان بين علامة وفئة…». لكل علاقة: الموديلات، المواصفات، المصادر وحالتها، الصفحات التي ستظهر
> فيها بالعربية والإنجليزية. تأكيد النشر يعني إدراج دايكن في هاتين الفئتين على الموقع العام.
> هل أنشر هاتين العلاقتين الجديدتين تحديدًا؟

Only a clear "yes" to that question publishes; any change to the selection needs a new summary
and a new yes.
