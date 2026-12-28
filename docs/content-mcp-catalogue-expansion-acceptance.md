# Catalogue expansion — acceptance checklist

Reference: [content-mcp-catalogue-expansion.md](content-mcp-catalogue-expansion.md).

Two different kinds of acceptance, kept apart on purpose:

* **Local JSON-RPC integration** — performed in the test suite on PostgreSQL 17 with real local
  OAuth consent and token exchange, ordinary non-superuser accounts and fictional data
  (`sitecontent/tests/test_expansion_acceptance.py`). Results below.
* **Real connector acceptance** (Claude and ChatGPT talking to staging) — **NOT VERIFIED**. It
  needs a deployment and a person; nothing in this PR deployed or enabled anything.

## A. Local JSON-RPC integration (performed, PostgreSQL 17)

| # | Scenario | Result |
|---|---|---|
| 1 | Inspect a fictional manufacturer's current portfolio | passed |
| 2 | Discover five missing relationships | passed |
| 3 | Prepare five new relationships | passed |
| 4 | Update two existing relationships in the same batch | passed |
| 5 | Record technical evidence for the new relationships (before they exist) | passed |
| 6 | Validate structured model groups and specifications | passed |
| 7 | Review the combined seven-entry batch | passed |
| 8 | Exclude one proposed relationship | passed |
| 9 | Prepare six selected entries (calculated summary sentence checked) | passed |
| 10 | Confirm and publish the six selected entries | passed |
| 11 | Verify all affected category pages | passed |
| 12 | Verify all affected brand pages | passed |
| 13 | Verify Arabic and English technical rendering (LTR English blocks) | passed |
| 14 | Confirm the excluded proposal remains unpublished | passed |
| 15 | Confirm no duplicate Supply rows exist | passed |
| 16 | Replay the successful execution (idempotent) | passed |
| 17 | Verify correct source mapping (by category and brand) | passed |
| 18 | Audit the publication operation | passed |
| 19 | Restore an ordinary update without deleting a creation | passed |
| 20 | Attempt a duplicate relationship creation (`already_exists`) | passed |
| 21 | Attempt creation without expansion permission | passed |
| 22 | Attempt publication after permission revocation | passed |
| 23 | Attempt creation from two batches (sequential over JSON-RPC; truly simultaneous on two DB connections in `test_expansion_concurrency`) | passed |
| 24 | Preserve an unrelated administrator draft | passed |
| 25 | Confirm an old connector retains existing behaviour | passed |

### A2. Multi-agent scenario (review round 2; performed, PostgreSQL 17)

`sitecontent/tests/test_expansion_multiagent.py`, through the real `/mcp` endpoint with real
local OAuth consent and token exchange: Agent A (editor + expansion, own OAuth client), Agent B
(editor + expansion, a different OAuth client) and a Manager (publisher + expansion), all
ordinary non-superuser accounts, fictional data.

| # | Step | Result |
|---|---|---|
| 1–2 | Both agents discover the same missing relationship | passed |
| 3 | Both create private batches | passed |
| 4–5 | Both propose the same combination, each with separate evidence and private notes | passed |
| 6 | Neither can read (by resource id or change id), open, cite or supersede the other's evidence; Agent A's second connection (same account) sees A's own research | passed |
| 7 | Manager reviews Agent A's proposal and its evidence | passed |
| 8 | Manager prepares the publication | passed |
| 9 | Agent B keeps researching (a new conflicting note) | passed |
| 10 | A's confirmation stays valid: it binds only A's approved evidence | passed |
| 11 | Manager publishes | passed |
| 12 | Exactly one Supply exists | passed |
| 13 | Only Agent A's approved evidence is associated | passed |
| 14 | Agent B's research is preserved, pending, private and still B's to find | passed |
| 15–16 | B's creation: `already_exists` on proposing, "already listed" on preparing; no duplicate | passed |
| 17 | B proposes an ordinary update reusing B's own research | passed |
| 18 | Manager reviews and publishes it | passed |
| 19 | History attributes A's sources to the creation and B's to the update | passed |
| 20 | Arabic and English public rendering (LTR model block; no private notes) | passed |

**Isolation guarantees.** Editorial ownership is the Django account. Separate accounts are
isolated: the private research, batches and proposals of one are invisible to the other (only
publishers review them). Several OAuth clients of **one** account are one editorial identity:
they share that account's research and batches. Separate OAuth clients do not create separate
editorial identities; give each independent agent its own account when isolation is wanted.

## B. Staging, with a person (NOT VERIFIED — to do after deployment, when Omar decides)

Use fictional or explicitly agreed test data; never real Daikin associations without Omar's
decision.

- [ ] Deploy; migration `sitecontent 0002` applied; flags off: no `opal_content_add_supply` in
      Claude or ChatGPT; the matrix works only where content is already on.
- [ ] `python manage.py content_permissions` dry run read; `--apply`; add one named test account
      to *Catalogue expanders* by hand (the command adds nobody).
- [ ] `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=1` (with `OPAL_MCP_CONTENT_ENABLED=1`) on staging.
- [ ] Old connector, not reconnected: still no `opal_content_add_supply`; ordinary updates work.
- [ ] Reconnect; the consent page shows *Adding brands to product categories* only for the
      account with the role; tick it.
- [ ] Matrix: a brand's existing and missing categories; the commercial note is shown.
- [ ] Validate one entry (`validate_only`); record a source for the missing cell; propose it.
- [ ] Public site unchanged before publication (category page, brand page, EN and AR).
- [ ] Prepare: the summary separates A–E, the sentence's numbers are right, section B explains
      the commercial meaning; the assistant asks plainly and waits for a clear yes.
- [ ] Publish; the category and brand pages show the new entry in EN and AR (LTR model block);
      no other row changed; audit passes.
- [ ] Replay publish: `idempotent_replay`, no second entry.
- [ ] Prepare a restoration of that operation: the creation is listed as not restorable; the
      restoration is not called complete.
- [ ] Revoke `expand_catalogue` from the test account after preparing another creation: publish
      refused, nothing changed.
- [ ] Admin: an edit form of the category opened before the publication is refused on save with
      the PUB- reference; a reloaded form saves and keeps the new row.
- [ ] Turn `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED` back to 0: add tool gone, prepared creations
      refused, created entries stay (remove in the admin if wanted).

Multi-agent (review round 2), with two named test editor accounts and one publisher:

- [ ] Both editors record evidence for the same missing combination; neither sees the other's
      in `opal_content_get_sources` (by resource id or change id).
- [ ] The publisher publishes editor A's proposal: only A's linked sources appear on the entry;
      editor B still finds B's research under the entry's resource id (`evidence_kind: pending`).
- [ ] Editor B proposing the same relationship gets `already_exists`; B can cite B's own
      research in an ordinary update of the entry.
- [ ] A source superseded while a preparation is running: the preparation or the publication is
      refused, never published on superseded evidence.

### Claude / ChatGPT specifics (NOT VERIFIED)

- [ ] Both clients list `opal_content_add_supply` only after reconnection with the box ticked.
- [ ] Both clients read back section B before asking, and pass only `operation_id` and
      `confirmation_reference` to publish.
- [ ] Neither client claims commercial availability from a missing relationship.
