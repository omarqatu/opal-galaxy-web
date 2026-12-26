# Album management over MCP — acceptance report (P3)

**Read this first.** Every result below comes from **simulated client journeys**: automated tests
that post JSON-RPC to the site's real `/mcp` endpoint with real OAuth access tokens (and, where a
browser would, post to the real upload endpoint as a signed-in user). They prove what the server
does with the calls a client would make. **None of them is acceptance testing in Claude or
ChatGPT.** How each client phrases a request, which tool it picks, whether it reads a summary back
and waits for a clear yes: that has **not** been verified, and is listed as NOT VERIFIED where it
matters.

* Environment: disposable local PostgreSQL 17.12 database, synthetic generated photographs, test
  accounts created by the tests (none of them superusers). No staging or production system, no
  real photograph, no real account was used.
* Tests: `sitemcp/tests/test_albums_acceptance.py` (one test class per scenario, numbered as
  below), plus the supporting modules `test_albums_service.py`, `test_album_publication.py` and
  `test_albums_mcp.py`.
* Run: `python manage.py test sitemcp.tests.test_albums_acceptance --noinput`.

## Summary

| # | Scenario | Server behaviour (simulated) | Real client |
|---|---|---|---|
| 1 | Complete new album | **PASS** | NOT VERIFIED |
| 2 | Shared media library | **PASS** | NOT VERIFIED |
| 3 | Independent membership | **PASS** | NOT VERIFIED |
| 4 | Album unpublication | **PASS** | NOT VERIFIED |
| 5 | Published album editing | **PASS** | NOT VERIFIED |
| 6 | Cross-session continuity | **PASS** | NOT VERIFIED |
| 7 | Interrupted uploads | **PASS** (server and upload endpoint); browser retry UI checked once by hand in a headless browser, not in CI | NOT VERIFIED |
| 8 | Restricted editor | **PASS** | NOT VERIFIED |
| 9 | Permission revocation | **PASS** | NOT VERIFIED |
| 10 | Feature flag rollback | **PASS** | NOT VERIFIED |
| 11 | Simultaneous editing | **PASS** | NOT VERIFIED |
| 12 | Visibility distinction | **PASS** | NOT VERIFIED |
| 13 | Material impact change | **PASS** | NOT VERIFIED |
| 14 | Safe preparation (autocommit) | **PASS** | not applicable |
| 15 | Existing connector compatibility | **PASS** | NOT VERIFIED |
| 16 | Album uploads are never published standalone | **PASS** | NOT VERIFIED |
| 17 | Retry-safe album creation | **PASS** (including simultaneous retries on separate connections) | NOT VERIFIED |
| 18 | Large library | **PASS** (measured; see mcp-albums.md, Large libraries) | not applicable |
| 19 | Feed visibility over MCP | **PASS** | NOT VERIFIED |

## The scenarios

### 1. Complete new album — PASS (simulated)

An editor's token creates an album with an **Arabic title only**; an upload batch for it; twenty
generated photographs uploaded through the upload endpoint with their positions; each described in
both languages; the batch placed. Verified: twenty photographs in the chosen order, all
**unapproved** and with **no feed card**; six previews returned in one call; a cover chosen by
`photo_id`; the album 404s publicly. A publisher prepares publication approving all, then publishes:
the album page answers 200, the cover is the chosen photograph, all twenty are approved and none of
them appears in the standalone gallery feed (independent feed behaviour).

### 2. Shared media library — PASS (simulated)

A second album built from five photographs of the first, found with `search_media`. Verified: the
number of Wagtail images and of `FieldPhoto` rows is unchanged (no file copied), the second album
holds exactly those five in order, and each reports the first album in `other_album_ids`.

### 3. Independent membership — PASS (simulated)

A shared photograph removed from the first album and the first album republished. Verified: it is
gone from the first album's live page, the second album's live membership is identical, and the
photograph is still approved.

### 4. Album unpublication — PASS (simulated)

The first album, sharing photographs with a second album and containing one photograph that also
has its own feed card, is unpublished in two steps. Verified: the first album is no longer live; the
summary listed the shared/standalone photographs as staying visible elsewhere; the second album's
live membership is unchanged; the standalone photograph is still in the feed; every photograph
keeps its approval.

### 5. Published album editing — PASS (simulated)

A published album renamed (Arabic), reordered, and given an extra photograph over MCP. Verified:
until publication the live page keeps the old title and order; `get_album` reports
`published_with_draft` and `reordered`; after publication the live album has the new title, the
reversed order and the extra photograph at the end.

### 6. Cross-session continuity — PASS (simulated)

An album and an upload of three photographs started with one OAuth client; one photograph described
and placed. Then a **different OAuth client with a new token** (another conversation, another
client) finds the album with `list_albums` (`state: unfinished`, searching the title), gets the same
version, sees one member, sees the upload batch with two photographs still to describe, a
`next_actions` entry saying so, and the batch in `list_batches`. Nothing came from the earlier
conversation.

### 7. Interrupted uploads — PASS (simulated)

* A `create_album` whose answer was lost is repeated with the same `request_key`: the same album.
* Five photographs chosen; photographs 2 and 4 "fail" and are retried last; photograph 1 is sent
  twice (lost answer). Verified: five items, not six; the duplicate reported `duplicate: true` with
  success; stored in the **selection order**, not arrival order.
* Placement when only three are described: three placed, two reported `not_placed`; the same call
  repeated adds nothing (`changed: false`); after describing the rest, placing again puts them
  **in their batch positions**, so the album reads 1-2-3-4-5. Five library photographs exist, not
  more.
* Through chat attachments (ChatGPT path, experimental flag on): positions 3, 1, 3, 2, 1 attached;
  three items stored, in positions 1-2-3; the repeats returned the existing item.
* The upload page's **Retry** button and server-side tally were exercised once in a headless
  browser in the development sandbox against a local server (a file failing with a server error
  showed Retry; retrying succeeded and kept its place; re-choosing an uploaded file showed
  "already uploaded"). That check is not part of the committed test suite (the repository has no
  browser tests) and is reported here as a manual check.

### 8. Restricted editor — PASS (simulated)

A Gallery Editor whose token holds **every** scope, including `albums:publish`,
`albums:unpublish`, `gallery:publish` and `gallery:unpublish`. Verified: preparing a publication,
preparing an unpublication, and executing either (with any id) are all refused; no album changed
state; the unapproved photograph is still unapproved; no publication request was even stored. The
editor can still rename the album.

### 9. Permission revocation — PASS (simulated)

An editor removed from the Gallery editors group mid-workflow: the next change is refused with a
message naming missing gallery permissions. A publisher who prepared a publication and is then
moved to Gallery editors: executing the prepared request is refused and the album stays
unpublished.

### 10. Feature flag rollback — PASS (simulated)

With an album published through MCP, `OPAL_MCP_ALBUMS_ENABLED` is turned off. Verified: no album
tool is listed and calling one is refused; creating a batch, listing items, categories and the
published-photograph listing work as before; the published album's membership and public page are
unchanged. (The full 32-combination flag matrix is `FlagMatrixTests` in `test_albums_mcp.py`.)

### 11. Simultaneous editing — PASS (simulated)

An MCP client reads an album's version; somebody saves a revision of the same album in Wagtail
(the admin's code path, `save_revision`); the MCP change is refused with "changed after you read
it" and the admin's change is intact. Read again, the MCP change goes through on top of the admin's
change, which survives.

### 12. Visibility distinction — PASS (simulated)

With two published albums sharing photographs and one photograph with its own card:

1. **Removing from one album's draft** changes neither live album.
2. **Hiding the photograph's own card** (the admin field, or now `opal_gallery_set_feed_visibility`
   -- scenario 19) removes it from the feed while it stays visible through its albums.
3. **Unpublishing a photograph globally** (the existing photograph tools) takes it off every album;
   both albums stay published.
4. **Unpublishing an album** takes that album off the site; its other photographs keep their
   approval; the other album stays published.

### 13. Material impact change — PASS (simulated)

A publication prepared approving one photograph, then, separately, each of: a **new revision**
(cover changed), the **photograph's text** changed, and the photograph **placed in another
published album**. Each time executing is refused ("Nothing was changed"), the album stays
unpublished and the photograph unapproved. For unpublication: prepared, then a second album sharing
photographs is unpublished (which changes what would leave the site), and executing is refused.

### 14. Safe preparation — PASS (autocommit)

A `TransactionTestCase` (no wrapping transaction, so every statement outside an explicit
transaction commits, as in production) drives the real `/mcp` endpoint: prepare a publication that
would approve a photograph, and prepare an unpublication of a live album. Verified afterwards, from
the database: the draft album is not live, the live album is still live, the photograph is still
unapproved, the album's rows are unchanged, and the home-page selection is identical.

### 15. Existing connector compatibility — PASS (simulated)

A token with exactly the pre-P3 scopes (`gallery:read gallery:write gallery:publish`), with the
album flag on. Verified: creating a batch, batch status, categories and the published listing all
work; the album tools are not listed; calling `create_album`, `update_album`, `add_album_photos` or
`prepare_album_publication` answers 403 (insufficient scope); `create_batch` with an `album_id` is
refused naming `albums:write`; the album is untouched.

### 16. Album uploads are never published standalone — PASS (simulated)

`Finding1AlbumUploadsAreNotPublishedStandalone` in `sitemcp/tests/test_albums_final_review.py`.
A batch started for an album, uploaded through the browser endpoint and fully described (every
item `ready`). Before the fix, `opal_gallery_prepare_publication` accepted both items (the test
failed with a prepared request for 2 photographs) and the review page offered *Publish selected*.
After: `prepare_publication` is refused for `all_eligible` and for named items;
`opal_gallery_list_items` gives the reason in `publication_blockers`; the review page has no
publish buttons and says why, and a forged `approve_confirm` POST publishes nothing;
`PhotoBatchItem.publish()` itself refuses. No photograph gets `show_in_feed` or approval. Placing
the uploads with `opal_gallery_add_album_photos` and publishing the album still approves them,
without a feed card. With the album deleted, the batch still refuses standalone publication and
its uploads can go into another album. A standalone batch still publishes with its own card.

### 17. Retry-safe album creation — PASS (simulated)

`Finding2AlbumCreationIsRetrySafe` and `Finding2SimultaneousRetries`. A call without
`request_key` is refused and creates nothing. A lost answer retried three times with the same key
and parameters returns the same `album_id` with `already_created: true`; one album and one
`AlbumCreationRequest` exist. The same key with a different English title, an added Arabic title
or another category is refused as a `request_key conflict` and creates nothing. Two keys with the
same title make two albums with different slugs. Keys are per account. A key whose album was
deleted is refused rather than recreating it. In a `TransactionTestCase`, four threads on four
database connections send the same creation at once: one album, exactly one `created: true`;
two threads sending one key with different titles: one album, one conflict.

### 18. Large library — PASS (measured)

4,009 photographs, 200 albums of 60, 100 with pending drafts. The unplaced search went from 12,653
rows read and 3.8 MB peak to 53 rows and 0.19 MB; `list_albums` from 299 queries and 2.75 s to 11
queries and 0.49 s. `Finding3MembershipIsAnsweredInSql` asserts the SQL membership answer equals
the previous Python computation (live rows, drafts, a published album with a pending draft that
swaps photographs, and a revision with malformed entries -- which used to raise and now is
skipped), that no read path loads every pending revision or materialises every editable album id,
that `list_albums` costs the same number of queries with more albums, and that its `locked` and
`public` values equal Wagtail's `get_lock()` and the one-album rule, including a scheduled album.

### 19. Feed visibility over MCP — PASS (simulated)

`Finding4FeedVisibility` and `Finding4FeedConsent`. Preparing changes nothing; the summary shows,
per photograph, the feed card before and after and its public albums, which photographs would be
visible nowhere, the home page cards removed (a home page photograph hidden), and no album moving.
Executing changes `show_in_feed` only: approval, featured, home page settings, text, category,
file, archive state and every album row are compared before and after and are identical; an
`opal.photo.feed_show` log entry is written; a retry replays. Refused, with nothing changed:
showing an unapproved or archived photograph; nothing to change; a photograph's text changed after
the summary; another photograph taking a home page slot after the summary; a wrong reference;
another connection; another account; the approval permission withdrawn before execution; the
direction's flag turned off before execution. Without `gallery:feed` -- even holding every other
scope -- the tools are unlisted and a call answers 403. The consent box is offered only to an
account with *approve field photos* while the tools are on, and no other box grants the scope.

## What remains to verify with real clients

Following the staging checklist in [mcp-albums.md](mcp-albums.md#staging-checklist), with test
photographs only:

* Claude and ChatGPT both reconnect and show the album consent boxes, and list the album tools.
* Each client picks the right tool for the Arabic requests in
  [mcp-albums.md](mcp-albums.md#saying-it-in-arabic), and asks when a title matches several albums.
* Before publishing or unpublishing, each client reads the summary back and waits for a clear yes.
* Previews render in each client and a cover suggestion is made from them.
* ChatGPT's attachment path into an album (experimental flag).
* The upload page on a real phone on a mobile connection.
