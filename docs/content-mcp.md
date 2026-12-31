# Content MCP

Content MCP extends the existing Site MCP server (`/mcp`) so that an authorised person, working
through an AI client such as Claude or ChatGPT, can inspect, audit, propose, publish (under
Policy 2) and restore **existing** website content. It adds no new transport, no new OAuth
server and no new confirmation mechanism: it reuses the JSON-RPC endpoint, the OAuth 2.1
authorization server, the tool registry and the client-mediated confirmation pattern already
used for the gallery.

**Off by default.** `OPAL_MCP_CONTENT_ENABLED=0` hides every tool and refuses every call.
Merging this changes nothing on any running site.

The operating guide for an AI agent is [`docs/opal-content-agent.md`](opal-content-agent.md).

**Catalogue expansion (P4.1)** — adding an existing brand to an existing product category, with
its own flag (`OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=0`), scope (`content:expand`) and permission
(`sitecontent.expand_catalogue`) — is specified in
[`docs/content-mcp-catalogue-expansion.md`](content-mcp-catalogue-expansion.md).

---

## 1. Architecture

```
MCP client ──JSON-RPC──▶ sitemcp/server.py ──▶ sitemcp/content_tools.py  (thin adapters)
                         (OAuth, scopes,                │
                          argument checks)              ▼
                                               sitecontent/  (transport-independent services)
                                               ├── permissions.py  flag, roles, native permission
                                               ├── registry.py     allowlisted resources/fields
                                               ├── resources.py    resolve, read, list, catalogue
                                               ├── formatting.py   catalogue contract (production renderer)
                                               ├── validation.py   validate without saving
                                               ├── proposals.py    batches, changes, FAQ add/reorder
                                               ├── sources.py      technical source registry
                                               ├── operations.py   prepare / execute / restore / history
                                               ├── engine.py       field-level publication engine
                                               ├── audit.py        audits, post-publication audit
                                               └── wagtail_hooks.py read-only admin views
```

Every rule (flag, permission, policy, evidence, validation, locking, binding) lives in
`sitecontent`. The adapters only unpack arguments, turn `ContentError` into a tool error, and
carry the descriptions. A future mobile API can call the same service functions and get the same
answers.

### Data model (`sitecontent` 0001, additive)

| Model | Purpose |
|---|---|
| `ContentBatch` | A named set of proposals (`CB-YYYYMMDD-XXXX`), author, OAuth client, channel. |
| `ContentChange` | One proposed field value: resource, field, server-recorded baseline (live value and live revision), proposed value, rationale, linked sources, status (proposed / published / superseded / withdrawn). |
| `TechnicalSource` | Evidence for a catalogue entry (`SRC-...`): document, manufacturer, market, year, edition, pages, models covered, claim, status (client-asserted), supersession chain. Never deleted. |
| `ContentOperation` | A prepared or executed publication (`PUB-...`) or restoration (`RST-...`): user, OAuth client, policy, selection, patches, impact hash, summary, expiry, state, result. Carries the four Django permissions `view_content`, `propose_content`, `publish_content`, `restore_content`. |
| `ContentOperationItem` | Field-level before/after record of an executed operation, with live and draft revision ids before and after, and the source references in force. |

### Publication boundaries

A change is published by publishing its **boundary** through Wagtail's own machinery:

| Resource | Boundary | How |
|---|---|---|
| `category`, `supply`, `know_item` | `ProductCategory` snippet (DraftStateMixin + RevisionMixin) | revision publish |
| `page_home`, `faq`, `page_service`, `service_item`, `page_content`, `content_section` | the Wagtail page | revision publish |
| `brand` | `Brand` row (not revisioned) | in-place save of the touched fields |
| `working_hours`, `working_day` | `ContactNumbers` site setting (not revisioned) | in-place save, full validation |

### Field-level isolation (the critical guarantee)

Publishing a field must never publish anything else, and must never discard another editor's
unpublished draft. For a revisioned boundary, `engine._apply_revisioned`:

1. builds new content from the **live** object (`serializable_data()`), not from the draft;
2. applies only the selected patches (by child primary key, so siblings are untouched);
3. saves it as a revision (`clean=False`, not logged) and publishes it (`log_action=True`),
   which writes the live row and children through modelcluster, keeping child ids;
4. re-reads the boundary inside the same transaction and verifies that every selected value took
   the approved value **and** that a digest of everything that was not selected is unchanged;
5. if there was a pre-existing draft, saves it again as the latest revision with the same
   patches carried into it (logged as an edit by the publisher), so the editor's work remains
   unpublished and is not lost.

Preparation refuses (excludes) a change when the draft changed the same field differently or
removed the item (`draft_conflict`, `draft_removed_item`), when the live value differs from the
baseline (`live_changed`), when the item was deleted, or when the boundary is not live,
scheduled, locked by someone else, in a workflow, an alias, or the user lacks the native publish
permission. Nothing is ever overwritten silently.

For non-revisioned boundaries (`Brand`, `ContactNumbers`) the touched fields are saved and a
snapshot of every other field and every other working-day row is compared before and after.

---

## 2. Capability matrix

| Resource type | Resource id | Editable fields | Add | Delete | Public locations |
|---|---|---|---|---|---|
| `category` | `category:<slug>` | name_en/ar, capacity_range, lead_en/ar, seo_title_en/ar | no | no | /products/<slug>/, home cards, menus |
| `supply` | `supply:<category>/<brand>` | models_text, specs, pending, nominal_tons_min/max, source, source_type | **only with catalogue expansion** (`opal_content_add_supply`; existing brand × existing live category) | **no** | category page, brand page (EN/AR) |
| `know_item` | `know_item:<id>` | title_en/ar, text_en/ar | no | no | category page |
| `brand` | `brand:<slug>` | line_en/ar, about_en/ar, seo_title_en/ar | no | no | /brands/<slug>/ |
| `page_home` | `page:<id>` | SEO title/description and section titles/leads (EN/AR) | no | no | home page |
| `page_service` | `page:<id>` | title, lead, list title, SEO title (EN/AR) | no | no | the service page |
| `service_item` | `service_item:<id>` | title, text (EN/AR) | no | no | the service page |
| `page_content` | `page:<id>` (privacy excluded) | title, lead (EN/AR) | no | no | the page |
| `content_section` | `content_section:<id>` | heading, body (EN/AR) | no | no | the page |
| `faq` | `faq:<id>` | question/answer (EN/AR), featured, order | **yes** (`opal_content_add_faq`) | **no** | FAQ page; home page when featured |
| `working_hours` | `working_hours` | hours_short_en/ar, working_hours_note_en/ar | no | no | footer, contact page |
| `working_day` | `working_day:<saturday…friday>` | is_closed, opens_at, closes_at, opens_at_2, closes_at_2 | no | no | contact schedule, open-now, structured data |

**SEO titles:** on `brand`, `category` and `page_service`, `seo_title_*` is the complete `<title>` of
that language's page, with no suffix. Empty keeps the automatic title. The languages are independent: an
English SEO title is never shown on the Arabic page (the home page's own pair does fall back to English).

**Never editable:** telephone, WhatsApp, email, address, map link, slugs and URLs, navigation,
images, logos, icons, brand names, brand/category creation or deletion, deleting, moving or
re-branding a catalogue entry (adding one is possible only through catalogue expansion), the
privacy policy, users, leads, settings other than the hours above. A
proposal touching any of them is refused per resource.

---

## 3. Tool reference

All tools are named `opal_content_*`, hidden unless the flag is on, and need a `content:*`
scope. Read tools are annotated `readOnlyHint: true`; `publish` and `restore` are
`destructiveHint: true`. `additionalProperties` is false everywhere: unknown arguments are
refused, and no tool accepts a "skip confirmation", "force" or "policy" argument.

| Tool | Scope | Role | What it does |
|---|---|---|---|
| `opal_content_capabilities` | content:read | viewer | Resource types, fields, formatting contract, evidence rule, policies, your permissions. |
| `opal_content_list` | content:read | viewer | Paginated list (≤100) with brand/category/search and `missing=specs|sources|pending|tonnage`. |
| `opal_content_get` | content:read | viewer | One resource: live values, draft state, public locations, pending proposals. |
| `opal_content_get_catalogue` | content:read | viewer | A category's brand rows, or a brand's categories. |
| `opal_content_catalogue_matrix` | content:read | viewer | Brand × category relationships (existing / missing / proposed), paginated; never implies commercial availability. |
| `opal_content_get_sources` | content:read | viewer | Technical sources (with superseded history). Research for a proposed relationship is shown only to its recorder and to publishers (`sitecontent/evidence_access.py`). |
| `opal_content_get_history` | content:read | viewer | Operation detail, batch detail, a resource's executed changes, or recent activity. |
| `opal_content_validate` | content:read | viewer | Compile and check values without saving; expected EN/AR rendering. |
| `opal_content_audit` | content:read | viewer | Deterministic read-only audit; post-publication audit with `operation_id`; `compare_only`. |
| `opal_content_create_batch` | content:write | editor | Start a batch. |
| `opal_content_propose_changes` | content:write | editor | Propose values for up to 100 resources; per-resource results. |
| `opal_content_add_supply` | content:expand | editor + expander | Propose NEW brand-category relationships (catalogue expansion flag); `validate_only` previews. |
| `opal_content_add_faq` | content:write | editor | Propose a new FAQ (added last, not featured by default). |
| `opal_content_reorder_faq` | content:write | editor | Propose a complete new FAQ order. |
| `opal_content_review_batch` | content:write | editor | Review, withdraw, link sources, close. |
| `opal_content_record_source` | content:write | editor | Record evidence; supersede an older source. |
| `opal_content_prepare_publication` | content:publish | publisher | Prepare (Policy 2): included/excluded with reasons, confirmation reference. |
| `opal_content_publish` | content:publish | publisher | Execute a prepared publication after a clear yes. |
| `opal_content_prepare_restoration` | content:restore | restorer | Prepare restoring an executed operation (full, by resource, by field). |
| `opal_content_restore` | content:restore | restorer | Execute a prepared restoration after a clear yes. |

---

## 4. Scopes, roles and the flag

### Scopes (connection limits)

`content:read`, `content:write`, `content:publish`, `content:restore` (and, for catalogue
expansion, `content:expand`) — all **consent-only**:
never in `DEFAULT_SCOPES`, stripped from what a client asks for, and added only when the person
ticks the matching box on the consent page **and** holds the matching role. Tokens issued before
Content MCP carry none of them and never gain them (no scope is added to an existing token or on
refresh). The scope columns were widened from 200 to 500 characters (`sitemcp` 0010) because the
full scope string now exceeds 200.

### Roles (account permissions)

Created by `python manage.py content_permissions` (dry run; `--apply` to write). The command
creates or narrows only these groups, never adds or removes a user, and never grants
`restore_content`.

| Group | Permissions |
|---|---|
| Content viewers | `sitecontent.view_content`, `wagtailadmin.access_admin` |
| Content editors | + `sitecontent.propose_content` |
| Content publishers | + `sitecontent.publish_content`, `catalog.change_productcategory`, `catalog.publish_productcategory` |
| Catalogue expanders | `sitecontent.expand_catalogue` only — combined with one of the groups above (see the expansion doc) |

`wagtailadmin.access_admin` is included because the OAuth consent page is under `/admin/`.
Publishing a page, a brand or working hours additionally needs the native permission the admin
already requires (page publish permission, `catalog.change_brand`, `core.change_contactnumbers`);
the role does not grant those. `restore_content` is granted to named people individually.

**Three independent layers:** scope (what the connection may do) ∧ content permission (which
part of the workflow the account takes part in) ∧ native Wagtail/Django permission (whether the
account may change that resource at all). OAuth consent never grants a Django permission. An
AI-editor account (Content editors) can never publish or restore, whatever its token says.

### Feature flag and policy

| Setting | Default | Effect |
|---|---|---|
| `OPAL_MCP_CONTENT_ENABLED` | `0` | Off: tools hidden from `tools/list`, every call refused (including execution of something prepared earlier), consent page offers nothing, instructions omit content. |
| `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED` | `0` | Catalogue expansion (needs the content flag too). Off: `opal_content_add_supply` hidden and refused, prepared creations refused at execution. |
| `OPAL_CONTENT_PUBLISHING_POLICY` | `bulk_publishing` | Only Policy 2 is operational. `manual_review` (Policy 1), `autonomous_publishing` (Policy 3) and any unknown value **fail closed**: nothing can be prepared or published. |
| `OPAL_MCP_PUBLICATION_REQUEST_MINUTES` | existing | Lifetime of a prepared operation (reused from the gallery). |
| `OPAL_CONTENT_FORBIDDEN_TERMS` | empty | Comma-separated terms that must never be published (e.g. the founder's name). A proposal containing one is refused without echoing the term, and the audit reports `forbidden_term`. Set it in the environment so the name is never committed. |

### What each role can read

* Only **public** content: live pages without a view restriction, and live categories with
  their rows. Unpublished pages, restricted pages and legal notices are neither readable nor
  editable. Legal notices are recognised by slug (`privacy`, `terms`, `cookies`, …) **or** by
  title (privacy / terms / cookie / legal, in English or Arabic), and the check runs again when
  publishing, so renaming a slug does not open one up.
* **Viewers and editors** see only their own batches and operations. In shared views (a
  resource's history, sources), the names of other people and connections are withheld.
* **Publishers and restorers** review everyone's work. They see and may prepare any author's
  batch (this is how an AI editor's proposals reach a person), with the names behind it.

---

## 5. Catalogue formatting contract

The contract is checked with the **production renderer itself** (`core/templatetags/opal.py`:
`model_groups`, `spec_rows`, `spec_parts`, `_MODEL_ID`, `_GROUP_LABEL`) and the public template
`catalog/includes/tech_panel.html`. There is no second parser.

* **models_text** — one line; items separated by ` · ` (space, U+00B7, space); group headings
  `Heading: ` (capital A–Z first, 2–41 characters, then colon and space). The first group may be
  unlabelled; later groups need a heading. Use structured `model_groups`
  (`[{heading, items}]`) and the server compiles the text, parses it back with the renderer, and
  reports `round_trip_mismatch` if the public page would show different groups or items.
* **Numeric continuation** — the renderer joins `50ZPM 36 · 48 · 60` into one item. This is
  reported as a warning, never rewritten.
* **Refrigerants** (`R32`, `R410A`, `R22`) are not model identifiers and are not highlighted.
* **specs** — one row per line, no blank rows, no bullets/HTML/Markdown; rows containing BTU are
  highlighted as capacity (`capacity_not_first` warns when the BTU row is not first).
* **pending=true** hides the specifications and shows "confirmed on the quote".
* **nominal tonnage** — only manufacturer-printed TR values, ≤2 decimals, min ≤ max; never
  derived from BTU.
* models_text and specs are English and render **left-to-right** (`dir="ltr" lang="en"`) on both
  the English and Arabic pages; validation and the post-publication audit render both.

`formatting_valid` never means technically correct.

---

## 6. Evidence

A **new or materially changed technical claim** on a catalogue entry — models_text or specs
whose material tokens change, nominal tonnage, or `pending=false` — can only be published with
a linked source that **applies to it**:

* recorded for the **same catalogue entry** (a source whose entry was deleted no longer counts);
* for **this field** (`applies_to_field`), or for the whole entry (`applies_to_field` empty). A
  source for `models_text` is never evidence for `specs` or tonnage. When a proposal names a
  field-specific source, it is linked only to that field's change; linking it to another
  field's change (at recording or in review) is refused.
* status `verified`, or `partially_verified`. Partial evidence is accepted as before but **never
  silently**: the publication summary marks the change, because the server cannot tell which
  claims of the text the source covers, and the publisher must check every figure.
* a `conflicting` source **for this field or the whole entry** blocks publication; one recorded
  for another field does not. `superseded` sources never count.
* a change of a linked source's status, a new link, or a removed link after preparation cancels
  the confirmation (the evidence is part of the impact hash).

**What counts as material.** Only certain layout is ignored: runs of spaces and line breaks,
the ` · ` separator, and a list comma or semicolon at the end of an item. Everything else is
kept exactly, so it needs a source when it changes: case, signs (`-10 °C` → `10 °C`), `≤`/`≥`,
`<`/`>`, `±`, `%`, decimals, units and exponents (`m²`), the hyphens, slashes, underscores and
spacing inside model identifiers (`ABC-123` → `ABC123`, `ABC/123` → `ABC-123`), electrical
supply strings, single values versus ranges, and the order of items. When in doubt the change
is treated as material. Nothing is rewritten.

Clearing a value, `pending=true`, and untouched legacy content need no evidence. Restorations
set a field back to a value that was itself published before; they need no new evidence, and
the original operation's `source_references` stay on its record. `capacity_range` on a category
is a technical claim but sources are recorded per catalogue entry, so it is not evidence-gated;
the publication summary warns the publisher to check it.

Source statuses are **client assertions** (`verification_basis = "client_assertion"`): the
server records what the agent says it read and verifies nothing. The server never fetches URLs.
Superseding a source marks the old one `superseded`; nothing is deleted.

---

## 7. Policy 2 — bulk publishing

1. `opal_content_prepare_publication(batch_id, include/exclude…)` re-reads every boundary,
   applies the evidence rule and the conflict checks, and returns: `operation_id`,
   `confirmation_reference`, expiry, every included change (before, after, public locations,
   sources, rendering), every excluded change with its reason, draft-preservation notes and the
   expected impact. Nothing changes.
2. The agent reads the summary back and asks plainly. Praise, thanks or silence is not a yes.
3. `opal_content_publish(operation_id, confirmation_reference)` — nothing else. Execution
   rechecks the flag, the role, the policy, the expiry, the user and OAuth client that prepared
   it, then locks the operation row and every boundary (in a fixed order), re-reads them and
   recomputes the **impact hash** (patches, live and latest revision ids, draft state, current
   values, evidence). Any difference cancels the operation: nothing is published and a fresh
   preparation is required. Otherwise all boundaries are applied inside one savepoint; any
   failure rolls everything back and records the operation as `failed`.
4. Repeating the call returns the stored result (`idempotent_replay: true`).

**One actionable confirmation per workflow.** Preparing the same batch again (for example after
dropping one change from the selection), by the same person through the same OAuth connection,
**supersedes** the earlier preparation: it is marked `cancelled` with "Superseded by PUB-…" and
its confirmation can no longer be executed; the new summary lists it under `supersedes`. A
re-preparation that fails (for example, the new selection has nothing publishable) retires the
earlier confirmation too: the person asked for a different selection. Other
people's preparations, other connections, other batches and executed operations are untouched.

**How it is enforced.** Every preparation, replacement, failed replacement and execution of a
workflow first locks the workflow's **parent row** — the batch for a publication, the restored
operation for a restoration. That row exists before the first confirmation does, so two
simultaneous *first* preparations queue there (locking the still-empty set of earlier
confirmations would let both through; this was reproduced on 489d848, where both stayed
executable). The later one then supersedes the earlier. A preparation that finds, once it holds
the lock, that a selected change was published, withdrawn or replaced meanwhile prepares nothing.
An execution racing a replacement either finished first (and stays executed and replayable) or
waits and is refused. Restorations work the same way per restored operation.

**Lock order** (the same everywhere, so no two writers wait for each other in a circle): the
parent row (batch, or restored operation) → operation rows → publication boundaries in key order.
Proposals, withdrawals, replacements, review writes and evidence links take the same batch lock,
so **a change is never withdrawn, replaced or given new evidence while an execution that
includes it is between its status check and its commit**: the writer waits, then sees the change
as published (a withdrawal then withdraws nothing and the review reports it as published; a
proposal reads the live value after the lock, so it starts from the published value). Before
this, a withdrawal could be reported as done while the change was published anyway (reproduced
on 489d848). A source's own status (for example, superseded by a newer source) is a fact of the
catalogue entry, not of the batch: a status change committed while an execution is running counts
as happening after that publication, and the publication records the evidence it checked.

**Selections.** `include_change_ids` must be a non-empty list of the batch's proposed change ids.
An empty exclusion list excludes nothing, but an exclusion that names nothing in the selection
(an unknown change id, category, brand or resource type) is refused, because a typo would publish
exactly what was meant to be held back.

**The final candidate is validated.** Selection, exclusion, missing evidence and conflicts can
leave only part of a related set. Every touched row is therefore validated **as it would be after
exactly the selected changes**, at preparation and again under the execution locks: tonnage min
≤ max and precision, the catalogue formatting contract (models_text, specs, pending), a day's
opening and closing times and closed-day rules, and FAQ positions. Only errors the selection
introduces block (`invalid_result`); an error the live row already has is legacy content and does
not block an unrelated fix. Excluding one patch can make another invalid, so exclusion repeats
until the remaining selection is clean. A live change of a sibling field between preparation and
execution that would make the result invalid cancels the execution. Restorations use the same
check. Editorial matters (one-sided language edits, `round_trip_mismatch`) are warnings.

**Proposals.** Proposing a field's current live value withdraws a pending proposal for that field
in the same batch (kept on record as `withdrawn`, reported as `status: withdrawn`); with no
pending proposal it is simply `unchanged`. A different value supersedes the pending one. Moving an
FAQ back to its live position in a reorder withdraws its earlier move. Proposals to one batch are
serialised, so concurrent proposals for one field leave exactly one pending. A withdrawn or
superseded change cancels any confirmation that included it.

`approval_mechanism = "mcp_client_mediated_confirmation"`: the server cannot see the person; it
binds the approval to the exact prepared selection, user, client and expiry, as the gallery does.

## 8. Post-publication audit

`opal_content_audit(operation_id=…)` re-reads every item: persisted value, whether the live
revision is still the one published, whether a preserved draft is still the latest, the EN/AR
technical-panel rendering for catalogue rows (LTR blocks, every item present), FAQ public
locations, and whether anything changed since. It is read-only and application-level: **it does
not verify the externally served website, caches or a CDN.** `compare_only=true` gives
before / after / now.

## 9. Restoration

`opal_content_prepare_restoration(operation_id, resource_ids?, fields?)` builds patches that
set each field back to its recorded `before` value, with the **after** value as the expected
current value. A field edited since (by anyone) is excluded as a conflict, never overwritten; a
deleted item is excluded; a created FAQ and a created catalogue relationship are not
restorable (no deletion through MCP; created relationships are listed in
`restoration_scope.non_restorable_creations`). Execution
uses the same engine, binding and locking as publication, is recorded as a new `RST-` operation
linked to the one it reverses, and is idempotent.

* **Selection.** Omit `resource_ids` and `fields` to restore the whole operation. Given lists
  must be non-empty and name only the operation's own resource ids and fields; an empty list, a
  wrong type or an unknown name is refused, never widened into a full restoration.
* **Completeness.** `restoration_scope` says whether the whole operation was requested and
  whether every item is included; a restoration that leaves items out (a created FAQ, a
  conflict) says "not a complete restoration".
* **A value changed and changed back** (A → B by MCP, then B → C → B in the admin) is restorable:
  the live value is what the operation left, so nothing newer is overwritten. Where Wagtail's
  revision history shows the item was published again since, `intervening_publications` lists
  it so the publisher can look before confirming. For brands and working hours (no revisions)
  this history does not exist.
* Single-field restoration touches no sibling field (the same digest check as publication), and
  a preserved draft is rebased, not discarded.

## 10. Conflicts — summary

| Situation | Result |
|---|---|
| Live value differs from the proposal's baseline | excluded at preparation (`live_changed`) |
| Draft changed the same field differently / removed the item | excluded (`draft_conflict` / `draft_removed_item`) |
| Draft changed other fields | published from live; draft preserved with the change carried in |
| Anything material changes between preparation and execution | operation cancelled, nothing changed |
| Two operations race on the same field | one wins, the other is cancelled (row locks) |
| Scheduled, locked, in workflow, alias, not live, no native permission | excluded |
| Restoration of a field edited since | excluded as a conflict |
| A selected change withdrawn or replaced after preparation | operation cancelled, nothing changed |
| Part of an FAQ reorder cannot be included | the whole reorder is excluded (`partial_reorder`) |
| A field missing from an old draft's stored JSON | not a conflict (the draft does not change it) |
| The page became a legal notice or restricted after the proposal | excluded at preparation and at execution |
| Only part of a related set selected (one end of a range, one time of a shift) | excluded as `invalid_result` |
| A sibling field changed live so the result would be invalid | execution cancelled |
| The same batch prepared again by the same person and connection | the earlier confirmation is superseded |
| An admin edit form opened before an MCP publication, saved after | refused (see "Concurrency with the Wagtail admin") |
| Two preparations of one workflow at the same moment | they queue on the batch (or restored operation); one confirmation remains |
| A withdrawal, replacement or evidence link while an execution of that change commits | it waits; then the change is published and the writer sees it so |
| Two operations on different fields of a brand or the contact settings executed in reverse order | allowed; an admin form opened between them is still refused |

## 11. Migrations

* `sitecontent 0001_initial` — five new tables. Additive; touches no existing table. Reversing
  drops the tables and therefore **all Content MCP records** (batches, proposals, sources,
  operation history); the website content itself is unaffected.
* `sitemcp 0010_widen_scope_columns` — `varchar(200)` → `varchar(500)` on three scope columns.
  Metadata-only on PostgreSQL. Reversible only while no stored scope exceeds 200 characters
  (a token with all content scopes would; revoke such tokens before reversing).

* `sitecontent 0002_catalogue_expansion` — `ContentChange.target_key` (+ index and a partial
  unique constraint), nullable `TechnicalSource.category`/`brand` FKs, the `expand_catalogue`
  permission. Additive; existing rows get defaults. See the expansion doc §10.

All are tested forwards and backwards on PostgreSQL 17 with data present.

## 12. Deployment and rollback

1. Merge and deploy as usual (Actions → Run workflow). The flag is off; nothing is visible.
2. On staging only, when Omar decides: run `python manage.py content_permissions` (read the dry
   run), then `--apply`; add named test accounts to the groups by hand.
3. Set `OPAL_MCP_CONTENT_ENABLED=1` on staging; reconnect the client and tick the content boxes.
4. Rollback: set the flag to `0` (immediate, no deploy of code needed beyond the env change).
   Published content stays as published; restore individual operations first if needed.

## 13. Staging acceptance checklist (NOT yet performed)

- [ ] Flag off: no `opal_content_*` tools listed in Claude and ChatGPT.
- [ ] Flag on, old connector: still no content tools until reconnected with the box ticked.
- [ ] Viewer account: capabilities and audit work; create batch refused.
- [ ] AI-editor account: proposes and records sources; cannot prepare or publish.
- [ ] Publisher: one supply row change with evidence, prepared, read back, published; public
      category and brand pages show it in EN and AR, LTR; sibling rows unchanged.
- [ ] An admin draft on that category survives (still unpublished, still contains the editor's
      edit and the published change).
- [ ] Change a value in the admin after preparation: publish refused, nothing changed.
- [ ] FAQ: add one (not featured), feature another, reorder; check home and FAQ pages.
- [ ] Working hours: add a holiday note in both languages, publish, then remove it.
- [ ] Restore the first operation; the audit shows the restoration linked.
- [ ] Set the policy to `manual_review`: preparation refused.
- [ ] Admin guard: open a brand's edit form in the admin, publish a change to that brand through
      MCP, then save the open form: refused with the PUB- reference; reload, edit, save: saved.
- [ ] Ordinary admin editing of a page, a category and the contact settings, with no MCP
      activity on them: saves and publishes exactly as before.

### ChatGPT / Claude specifics

- [ ] Both clients show the consent page with the content boxes only for role holders.
- [ ] Both clients render the prepared summary and wait for an explicit yes.
- [ ] Both clients pass only `operation_id` and `confirmation_reference` to publish.

## 14. Example conversations (Arabic)

**تصحيح تنسيق صف في الكتالوج**

> **المستخدم:** راجع صفوف Testbrand في فئة الكاسيت.
> **المساعد:** (`opal_content_audit` نطاق الماركة) وجدتُ في الصف `supply:tst-cat0/testbrand0` فاصلاً غير صحيح بين الطرازين. أقترح كتابته بالفاصل المعتمد دون تغيير أي طراز. هل أحضّر الاقتراح؟
> **المستخدم:** نعم.
> **المساعد:** (`create_batch` ثم `propose_changes` بـ`model_groups`، ثم `prepare_publication`) سيتغيّر حقل الطرازات من «ZX1·ZX2» إلى «ZX1 · ZX2» على صفحتي الفئة والماركة بالعربية والإنجليزية، ويظهر فوراً بعد النشر. لا توجد تغييرات مستبعدة. هل أنشر هذا التغيير بالضبط؟
> **المستخدم:** نعم، انشر.
> **المساعد:** (`publish`) نُشر. (`audit` بمعرّف العملية) القيمة محفوظة والعرض سليم في اللغتين؛ لم يُتحقَّق من الموقع الخارجي أو التخزين المؤقت.

**إشعار عطلة**

> **المستخدم:** أضف ملاحظة أننا مغلقون يوم 1 يناير.
> **المساعد:** سأقترح الملاحظة بالإنجليزية والعربية الفصحى. تنبيه: الملاحظة لا تنتهي تلقائياً، وتبقى حتى تُزال. هل أحضّر النشر؟

**عبارة غامضة**

> **المستخدم:** ممتاز، شكراً.
> **المساعد:** هل تريد أن أنشر التغييرات الثلاثة المحضّرة الآن؟ أحتاج موافقة صريحة.

## 15. Limitations

* Approval is client-mediated: the server cannot prove a human said yes; it binds the approval
  to the exact prepared operation, user, client and expiry.
* Source statuses are the agent's assertions; the server verifies no document.
* Post-publication verification is application-level only (no external fetch, no CDN check).
* No deletion of anything; FAQ creation is the only "add". Created FAQs are not restorable.
* Edits made directly in the Wagtail admin are recorded by Wagtail's history, not here.
* Publishing a catalogue category saves every row of that category (Wagtail/modelcluster
  behaviour); query count per publication grows with the size of the category, not with the
  number of selected changes.
* Not tested in a real Claude or ChatGPT session; the acceptance scenarios run through `/mcp`
  with real local OAuth tokens in the test suite.
* **Concurrency with the Wagtail admin** — see the section below.
* `round_trip_mismatch` is a warning, not a refusal: the public renderer would merge or split the
  items differently from the structured input. It is shown at proposal and in the summary,
  because some merges are intended.
* Audits return at most 500 findings, most severe first. When the cap is hit, `truncated` is
  true, `complete` is false and `truncation_note` says the audit is not complete and must not be
  reported as complete; narrow the scope or use `min_severity`. Source lists return at most 200,
  and `total` is the true count.
* Times are minutes (`HH:MM`); a stored value with seconds reads as its minute.

### Concurrency with the Wagtail admin

Row locks serialise Content MCP with itself but cannot protect an admin edit form that was
opened **before** a publication and is submitted **after** it committed: that form carries the
old values of every field. So every admin edit form of an object Content MCP can publish
(categories with their brand rows, the home page with its FAQ, service and content pages, brands,
the contact settings with the working hours) carries a hidden marker — the last committed Content
MCP change to that object when the form was rendered (`sitecontent/admin_guard.py`, installed
through Wagtail's own `base_form_class` extension point, as the photograph guard is).

**The marker follows the order changes were committed.** It is the newest operation *item* id of
the object, not the newest operation id: operations are numbered when prepared and can be
executed in another order on plain objects (two fields of a brand, of the contact settings, or two
working-day rows; 489d848 used the operation id and let such a stale form through — reproduced).
Items are written only by a successful execution, inside its transaction, under the object's row
lock, so the next execution on the object numbers its items after the earlier ones committed;
failed, cancelled, expired and rolled-back operations leave no items and never move the marker.
For categories and pages the sequence cannot happen at all: the earlier confirmation names the
live revision, which the later execution replaced, so it is cancelled (tested).

**A missing marker** is accepted only while Content MCP has never changed the object (a tab
opened before deployment, a script): there is nothing it could overwrite. Once Content MCP has
changed it, a submission without the marker is refused like a stale one. The real edit forms of
all six guarded models render it (tested through the admin views).

**Where the refusal shows.** A stale form detected while validating (case A) is shown again with
the person's own input and the message, so nothing typed is lost. One detected at save time
(case C) has rolled the save back; `sitecontent.middleware.ContentMcpAdminMiddleware` turns it
into the same message on the reloaded edit page (no server error). In that rare case the typed
edits are not kept; the message says so and asks the person to make the edit again.

| Case (tested in `sitecontent/tests/test_admin_concurrency.py` and `test_final_concurrency.py`) | Result |
|---|---|
| A. Form opened before an MCP publication, saved after | **refused** with "changed through Content MCP (PUB-…) after you opened this form"; nothing is written; reloading gives a current form that saves. Before this round the stale save silently put the old values back (reproduced on the reviewed commit). |
| B. Admin draft saved while MCP prepares | before the preparation finished: preserved and rebased; after it: the execution is cancelled. Never lost. |
| C. Admin save validated before an MCP execution commits, saved after | **refused for every guarded model** — the form re-checks the marker when saving, under the execution's own row lock, inside a transaction that lasts until the save is complete: the one Wagtail saves snippets and settings in, and, for pages, the one `ContentMcpAdminMiddleware` runs the admin page edit view in (Wagtail saves a page in several steps without one). Either the execution committed first and the form is refused, or the save holds the lock through Wagtail's save and publication and the execution, finding the page changed, is cancelled. On 489d848 an execution could commit between the page form's check and Wagtail's save, and the old FAQ answer was put back (reproduced). |
| D. Admin and MCP change the same catalogue row | admin first: the MCP confirmation is cancelled; MCP first: the stale admin form is refused (A). |
| E. Working hours | as A and D. |
| F. Unrelated unpublished admin draft | preserved and rebased (`test_publication`). |

Ordinary admin editing is unchanged: two admins editing the same object are handled by Wagtail's
own concurrent-editing notices as before. The page edit view now runs in one database transaction
(as Django's `ATOMIC_REQUESTS` would do), so a failure part-way through a page save leaves nothing
half-saved; it takes no lock beyond the page being edited, and only for that request.

**Remaining limitation.** A page form saved *programmatically* outside a transaction (no such code
exists in this project) still re-checks in a transaction of its own, which cannot hold the lock
through the caller's later save. Through the admin no window remains. Not a deployment blocker.
The guard costs one indexed-by-primary-key query when an edit form is rendered, one when it is
validated, and one row lock plus one query when it is saved; with no Content MCP history the
query finds nothing.

### Forbidden terms

`OPAL_CONTENT_FORBIDDEN_TERMS` is empty by default, and **an empty list enforces nothing**: the
rule that the founder's name never appears on the site is enforced only once the organisation
sets the name in its own server environment. The terms are never committed, never returned by any
tool (capabilities, schemas, errors, audits) and never echoed. They are checked when proposing,
when preparing a publication **or a restoration** (an old value being restored may predate the
rule), and again when executing (the setting may have changed since preparation).

## 15a. Measured query counts (PostgreSQL 17, test suite)

The small site has 2 categories × 2 brands; the grown site has 6 × 12 = 72 catalogue rows.

| Path | Small | Grown | Note |
|---|---|---|---|
| list supply (100/page), missing sources, catalogue by category or brand | 2 | 2 | constant |
| get one resource / list FAQ | 3 / 3 | 3 / 3 | constant |
| audit all | 18 | 16 | constant |
| prepare publication, 2 vs 12 changes on one category | 20 | 20 | constant per boundary (final-candidate validation, the workflow lock, superseding an earlier preparation) |
| execute publication, 2 vs 12 changes on one category | 111 | 111 | constant in the number of changes; grows with the category's rows (Wagtail revision publish) |
| propose, 2 vs 12 resources (2 fields each) | 25 | 141 | ≈ 11.6 per resource (validation, resolution, the batch lock, the live value re-read under it) |
| review batch | 7 | 17 | 1 per resource |
| post-publication audit (renders EN + AR once per row) | 11 | 49 | ≈ 4 per resource |
| compare (no rendering) | 7 | 25 | ≈ 2 per resource |

These bounds are enforced in `sitecontent/tests/test_performance.py`.

## 16. Deferred

* **Policy 1 — manual review** (each change approved separately) and **Policy 3 — autonomous
  publishing** within a governance policy are named, visible in `opal_content_capabilities`,
  and fail closed. Implementing either needs its own decision and PR.
* Images, navigation, new pages, brand/category creation, deletion, privacy-policy edits.
