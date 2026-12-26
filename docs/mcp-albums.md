# Album management over MCP (P3)

Conversational management of gallery albums through the site's MCP server: find, create, edit,
fill, order, front, publish and unpublish albums from Claude or ChatGPT, with uploads going
straight into an album. **Off by default** (`OPAL_MCP_ALBUMS_ENABLED=0`) and invisible to every
connector authorised before it existed.

This document is for whoever runs the site. The protocol-level spec is
[mcp-spec.md](mcp-spec.md); giving a person access is [mcp-onboarding.md](mcp-onboarding.md);
what albums are on the public site is [gallery-albums.md](gallery-albums.md); the acceptance
results are [mcp-albums-acceptance.md](mcp-albums-acceptance.md).

## Contents

1. [Architecture](#architecture)
2. [Tool reference](#tool-reference)
3. [Permissions](#permissions)
4. [Scopes, consent and reconnecting](#scopes-consent-and-reconnecting)
5. [Settings in Coolify and the flag matrix](#settings-in-coolify-and-the-flag-matrix)
6. [Uploading into an album](#uploading-into-an-album)
7. [Four operations that are not the same](#four-operations-that-are-not-the-same)
8. [Publishing and unpublishing an album](#publishing-and-unpublishing-an-album)
9. [Picking up work in a new conversation](#picking-up-work-in-a-new-conversation)
10. [Choosing a cover with previews](#choosing-a-cover-with-previews)
11. [Untrusted content](#untrusted-content)
12. [Audit and recovery](#audit-and-recovery)
13. [Performance](#performance)
14. [Migration impact, rollback and data-loss risks](#migration-impact-rollback-and-data-loss-risks)
15. [Staging checklist](#staging-checklist)
16. [Limitations](#limitations)
17. [Mobile notes](#mobile-notes)
18. [Saying it in Arabic](#saying-it-in-arabic)

## Architecture

```
MCP client ──JSON-RPC──▶ sitemcp/server.py ──▶ sitemcp/album_tools.py   (adapters: arguments in,
                         (scope check,                                    ToolError out, images)
                          argument check)              │
                                                       ▼
                                  sitemcp/albums.py             reading, drafting, uploads
                                  sitemcp/album_publication.py  prepare / execute, publish & unpublish
                                                       │
                                                       ▼
                    Wagtail: Page revisions, locks, workflows, publish/unpublish, log entries
                    core: GalleryAlbumPage, GalleryAlbumItem, FieldPhoto, core.visibility
```

* **The service modules hold every rule** -- permissions, flags, versions, locks, bindings. The
  tool module only unpacks arguments. A later authenticated API (for the mobile application)
  can call the same functions and get the same answers.
* **Every album change is a Wagtail revision.** `save_revision` with the MCP user as the author.
  The live page is never written by an edit; only `Revision.publish` and `Page.unpublish`, called
  with the acting user and Wagtail's own permission checks, change what visitors see.
* **The photograph library is the one library.** An album holds `GalleryAlbumItem` rows pointing
  at `FieldPhoto`; reusing a photograph in another album adds a row and never copies a file.
* **Uploads keep their pipeline.** Into an album, a batch works exactly as before -- private
  storage, the privacy confirmation, EXIF stripped, duplicates refused -- and the batch records
  which album it is for. Placing a described upload makes an *unapproved* library photograph
  with no gallery card of its own (`PhotoBatchItem.place_in_library`, status `placed`).
* **New tables:** `sitemcp_albumpublicationrequest` (prepared album publications and
  unpublications), one nullable column, `sitemcp_photobatch.album_id`, and one boolean,
  `sitemcp_photobatchitem.added_to_album`. Nothing else changes in the database.

## Tool reference

Seventeen tools: fifteen album tools and two feed-visibility tools, all hidden from
`tools/list` unless `OPAL_MCP_ALBUMS_ENABLED` is on, and all refusing if called while it is off
(the feed-visibility tools also need publication or unpublication through MCP to be on). Every id is stable (`album_id`, `photo_id`, `batch_id`);
positions in a list are never ids.

| Tool | Scope | Changes | What it does |
|---|---|---|---|
| `opal_gallery_list_albums` | `albums:read` | nothing | Search by English or Arabic title; filter by category and state (`all`, `published`, `draft`, `unfinished`, `unpublished_changes`, `unpublished`); sort; paginate. Counts, cover, real public visibility, public URLs only when actually public, and an `ambiguity_note` when several match. |
| `opal_gallery_get_album` | `albums:read` | nothing | One album: ordered members (paged), cover and its fallback, draft and live revision, `version`, unapproved/archived/missing photographs, warnings, changes since published, upload batches, next actions. |
| `opal_gallery_get_album_preview` | `albums:read` | nothing | Up to six small re-encoded previews of the album's own photographs in one call, numbered by `image_index`. Needs `OPAL_MCP_IMAGE_PREVIEW_ENABLED`. |
| `opal_gallery_search_media` | `albums:read` | nothing | The central library: text, category, state (`approved`, `not_approved`, `in_feed`, `album_only`, `unplaced`), in or not in an album. Where each photograph is used and whether it is publicly visible. |
| `opal_gallery_list_batches` | `albums:read` | nothing | This account's upload batches, open ones by default, optionally for one album. |
| `opal_gallery_create_album` | `albums:write` | a draft | Title in English **or** Arabic **or** both; no description; unique slug. **`request_key` is required** (see [Creating an album safely](#creating-an-album-safely)). |
| `opal_gallery_update_album` | `albums:write` | the draft | Titles, category, featured, home page, orders. Omitted fields are kept; the slug never changes. |
| `opal_gallery_add_album_photos` | `albums:write` | the draft | Library photographs by `photo_id`, or a batch's described uploads by `batch_id`, at the end or a 1-based `position`. Order kept; duplicates reported, never added twice. |
| `opal_gallery_remove_album_photos` | `albums:write` | the draft | Out of **this album's draft only**. |
| `opal_gallery_reorder_album_photos` | `albums:write` | the draft | A full permutation (must name every photograph once, at most 1,000), or one photograph moved. |
| `opal_gallery_set_album_cover` | `albums:write` | the draft | Chooses the cover; says which photograph fronts the album until an unapproved choice is approved. |
| `opal_gallery_prepare_album_publication` | `albums:publish` | nothing | The full effect of publishing, measured; a request id and `confirmation_reference`. |
| `opal_gallery_publish_album` | `albums:publish` | **the website** | Executes exactly what was prepared, or nothing. |
| `opal_gallery_prepare_album_unpublication` | `albums:unpublish` | nothing | The full effect of taking the album off the site. |
| `opal_gallery_unpublish_album` | `albums:unpublish` | **the website** | Executes exactly what was prepared, or nothing. Deletes nothing. |
| `opal_gallery_prepare_feed_visibility` | `gallery:feed` | nothing | `photo_ids` (up to 100) and `show_in_feed` true/false: the measured effect of giving those photographs their own gallery card, or taking it away -- cards gained or lost, photographs that would be visible nowhere, the home page, and proof that no album moves. |
| `opal_gallery_set_feed_visibility` | `gallery:feed` | **the website** | Executes exactly what was prepared, or nothing. Changes `show_in_feed` only. |

Existing tools that changed, compatibly:

* `opal_gallery_create_batch` takes an optional `album_id` (needs `albums:write` on the token,
  the flag, and the right to edit that album). Without it, it is the tool it always was.
* `opal_gallery_upload_attachment` takes an optional `position` (the photograph's place, from 1,
  in the person's selection). In an album batch, attaching the same photograph again returns the
  copy already there with `already_uploaded: true` instead of an error.
* `opal_gallery_list_items` reports `in_media_library`, and a `placed` item has
  `published: false` -- its photograph exists but is not approved.
* `opal_gallery_prepare_publication` / `opal_gallery_publish` and the browser review page
  **refuse items of a batch started for an album**, with the reason in `publication_blockers`.
  Standalone publication approves a photograph *and* gives it its own feed card; an upload meant
  for an album reaches the site only through its album. The batch remembers this
  (`PhotoBatch.album_destination`) even if the album is later deleted.

### Creating an album safely

`request_key` is required: a fresh unique string (a UUID is ideal) for every album the person
means to create, and **the same key only to retry that same creation** after an answer was lost.
It is stored durably (`AlbumCreationRequest`, unique per account and key):

| Call | Result |
|---|---|
| New key | A new album, even if another album already has this title |
| Same key, same titles and category | The album the first call made, `already_created: true`; nothing new |
| Same key, different titles or category | Refused, `request_key conflict`, nothing created |
| Same key, its album since deleted | Refused; nothing recreated silently -- use a new key |
| Two identical calls at the same moment | One album; both answers name it (the gallery row lock serialises them; the unique constraint backs it) |

### Versions and conflicts

Every change names `album_version` (`"r<revision id>"`, from `get_album` or the last change). If
somebody saved the album since -- in Wagtail or over MCP -- the change is refused with the current
version and nothing is saved, including when the change would no longer even fit (a reorder
naming photographs that have since changed). The one exception is a change **already in place**: a retry after a
lost answer is reported as success (`changed: false`) rather than as a conflict, so a client that
never saw the first answer does not redo or abandon the work.

## Permissions

Wagtail decides. The scopes only open the door to asking.

| | Gallery editor | Gallery publisher | No gallery role |
|---|---|---|---|
| List, read, search, preview albums | yes | yes | no |
| Create, edit, add, remove, reorder, cover | yes | yes | no |
| Upload into an album | yes | yes | no |
| Approve photographs | **no** | yes | no |
| Publish an album | **no** | yes | no |
| Unpublish an album | **no** | yes | no |
| Offered the album box on the consent page | yes | yes | no |
| Offered the album publish / unpublish boxes | **no** | yes (if the flags are on) | no |

* "Gallery editor" and "Gallery publisher" are the groups `python manage.py gallery_permissions
  --apply` creates ([gallery-permissions.md](gallery-permissions.md)). No new permission exists.
* Which albums an account may touch is Wagtail's page permission policy, asked directly: an album
  the account cannot edit reads as "not found", never as "forbidden".
* Publishing needs Wagtail's `publish` on the album **and** `core.approve_fieldphoto` when it
  approves photographs. Unpublishing needs Wagtail's `publish` (that is what `can_unpublish`
  checks). Both are checked when the request is prepared **and again when it is executed**, so
  taking a right away between the two works.
* A page locked by somebody else, in a moderation workflow, or with a scheduled publication is
  refused with a reason, and nothing is changed. A schedule is looked for where Wagtail keeps it:
  the page, the draft revision and any scheduled revision. Unpublishing an album with a pending
  schedule is refused too: Wagtail's unpublish would otherwise cancel the schedule silently.

## Scopes, consent and reconnecting

| Scope | How it is granted |
|---|---|
| `albums:read` + `albums:write` | Together, only by ticking **Albums** on the consent page |
| `albums:publish` | Only by ticking **Publishing albums**, which needs the Albums box too |
| `albums:unpublish` | Only by ticking **Unpublishing albums**, which needs the Albums box too |
| `gallery:feed` | Only by ticking **Gallery feed**, offered to accounts with *approve field photos* when the feed tools are on; implied by no other box |

All five are consent-only: the authorization endpoint strips them from whatever a client asks for
and adds them back only for ticked boxes. Each box is shown only when it could work -- the flags
are on and the account has the right -- so nobody is offered a capability that would be refused.

**Existing connectors gain nothing.** A token keeps the scope string it was granted, a refresh can
narrow it and never widen it, and no scope is added after issue. To use albums, a person removes
the connector and adds it again (Claude: Settings → Connectors; ChatGPT: Settings → Connectors /
Apps), signs in and ticks the boxes. Until then the connector keeps working exactly as before and
does not even list the album tools.

## Settings in Coolify and the flag matrix

```bash
OPAL_MCP_ALBUMS_ENABLED=0          # this phase: album management over MCP
OPAL_GALLERY_ALBUMS_ENABLED=0      # albums visible to visitors at all (P2)
OPAL_MCP_PUBLICATION_ENABLED=0     # publishing over MCP (photographs, and now albums)
OPAL_MCP_UNPUBLICATION_ENABLED=0   # unpublishing over MCP (photographs, and now albums)
OPAL_MCP_IMAGE_PREVIEW_ENABLED=0   # previews of photographs over MCP
OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=0  # experimental: chat attachments (ChatGPT)
```

Set them in Coolify → the application → **Environment Variables**, then redeploy. They are read at
request time: no migration and no data change is involved in turning any of them on or off.

| `OPAL_MCP_ALBUMS` | `GALLERY_ALBUMS` | `PUBLICATION` | `UNPUBLICATION` | `IMAGE_PREVIEW` | Result |
|---|---|---|---|---|---|
| 0 | any | any | any | any | No album tool listed or callable; no album consent box; `create_batch` with `album_id` refused. Everything else as before. |
| 1 | 0 | any | any | any | Drafting works. `get_album` warns that published albums are not public. **Publishing an album is refused** (it would go live unseen and appear later without anyone being asked); its consent box is not offered. |
| 1 | 1 | 0 | any | any | Drafting works; album publishing refused, box not offered. |
| 1 | 1 | 1 | any | any | Album publishing works for publishers who ticked the box. |
| 1 | any | any | 0 | any | Album unpublishing refused, box not offered. |
| 1 | any | any | 1 | any | Album unpublishing works for publishers who ticked the box. |
| 1 | any | any | any | 0 | `get_album_preview` refuses, naming the setting; nothing else changes. |
| 1 | any | any | any | 1 | Previews work. |

Feed visibility (`gallery:feed`) follows the same flags per direction: showing a card needs
`OPAL_MCP_ALBUMS_ENABLED` and `OPAL_MCP_PUBLICATION_ENABLED`; hiding one needs
`OPAL_MCP_ALBUMS_ENABLED` and `OPAL_MCP_UNPUBLICATION_ENABLED`. With neither direction on, both
tools are unlisted and the consent box is not offered. Each flag is checked again at execution.

`OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED` is independent: with it on, attachments can go into an album
batch exactly as into any batch, with `position` and retry-safe duplicates; with it off, uploading
into an album is through the browser link.

All 32 combinations of the first five are exercised by `FlagMatrixTests` in
`sitemcp/tests/test_albums_mcp.py`.

## Uploading into an album

1. `opal_gallery_create_batch` with `album_id` → an upload link for this album.
2. The person opens it in a browser, signed in, reads the privacy notice in English and Arabic
   and ticks the confirmation themselves. **No tool can tick it.** The page says which album the
   photographs are for.
3. They choose photographs. Each file is sent with its place in the selection; a file that fails
   gets a **Retry** button and keeps its place; a file sent twice (a lost answer) is reported
   "already uploaded" and stored once. The tally comes from the server, so it stays right.
4. The assistant describes each photograph (`opal_gallery_bulk_update_metadata`), in English and
   formal Arabic.
5. `opal_gallery_add_album_photos` with `batch_id` places every described upload: each becomes a
   library photograph -- **unapproved, without a card of its own** -- and joins the album's draft
   in the batch's order. Uploads still being described are listed as `not_placed`; placing
   again later adds them where the batch order puts them, not at the end. Repeating the call adds
   nothing twice. An upload the album has already taken in once is not added again by a later
   placement (`already_added_before`): if it is missing from the album, an editor removed it,
   and only naming it in `item_ids` puts it back. If the album change fails (somebody edited the
   album meanwhile), the photographs stay in the library and the next placement adds them.

ChatGPT can attach photographs instead (`opal_gallery_upload_attachment`, experimental): the
privacy confirmation must still have been given in a browser first, and `position` keeps the
order across retries.

## Four operations that are not the same

| Operation | Tool | What changes | What does **not** change |
|---|---|---|---|
| Remove a photograph from one album | `opal_gallery_remove_album_photos` | That album's draft (and its live page once republished) | The photograph, its approval, its own card, every other album |
| Show or hide a photograph's own gallery card | `opal_gallery_prepare_feed_visibility` / `opal_gallery_set_feed_visibility`, or the Field gallery admin (*Show in the gallery feed*) | Its standalone card (`show_in_feed`) | Its approval; every album it is in; its home page settings |
| Unpublish a photograph everywhere | `opal_gallery_prepare_unpublication` / `opal_gallery_unpublish` | Its approval: it leaves its card **and every album** | The albums themselves stay published |
| Unpublish an album | `opal_gallery_prepare_album_unpublication` / `opal_gallery_unpublish_album` | The album page leaves the site | Every photograph's approval, its card, every other album |

Each tool's result says its own scope in words. The album unpublication summary lists which
photographs stop being visible anywhere and which stay visible elsewhere, before anything happens.
Showing or hiding a photograph's own card over MCP is two-step, like publication: the summary is
measured (the change is applied in a transaction that is rolled back), lists every photograph
that would be visible nowhere afterwards and every home page card gained or lost, and binds the
request to each photograph's fingerprint, that impact, the connection and a confirmation
reference. It needs `gallery:feed` and *approve field photos* -- the permission the admin form
already demands for this field -- checked again at execution. Showing needs the photograph
approved and not archived; it never approves anything.

## Publishing and unpublishing an album

The same two-step shape as photograph publication, with the same reasoning: one call writes down
exactly what would happen and changes nothing; a second call names that record, and only that.

**Preparing** measures rather than predicts. Inside a transaction it applies the publication --
approvals, the album's fields, its rows, `live` -- asks the shared gallery selection what the home
page and every public album look like, and raises out of the transaction. That undoes it in
autocommit and inside an outer transaction alike (tested both ways, including with
`TransactionTestCase`). The summary says:

* how many photographs will be shown, and which are left out (unapproved and not named, archived,
  gone);
* every photograph that will be **approved**, and for each: whether it then gets its own gallery
  card, and which *other* published albums will start showing it;
* the cover after publication; what changed compared with the live version; settings changes;
* the home page: whether the album takes a place, what drops off;
* any other album whose count or cover changes.

Approval is part of a publication only for photographs named in `approve_photo_ids` (or all, with
`approve_all_unapproved`), only if they are unapproved members of the draft, at most 100, and only
when their alt text exists in both languages (the Arabic actually Arabic).

**Executing** re-checks the permissions, locks the album's page row and then its photographs in
ascending id order (the order every writer uses), recomputes the facts and compares a hash of
them with the one stored at preparation. The hash binds: the album, the revision being published,
the live revision, every member with its cover flag and its photograph's fingerprint, the
photographs to approve, what will be shown, the cover, the home page effect, the exposure of each
approved photograph and the effect on other albums. Anything different refuses the request,
cancels it and changes nothing. The request is also bound to the user, the OAuth client (another
connection cannot run it), the operation (a photograph request id cannot run an album
unpublication, or the reverse), an expiry (`OPAL_MCP_PUBLICATION_REQUEST_MINUTES`, ten minutes by
default) and a confirmation reference derived from it. It is used once; repeating the call
returns the first result with `idempotent_replay: true`. Using it up, doing the work and storing
the result happen in one transaction under the request's lock, so a failure part-way (a database
error, a lost process) leaves the request unused and retryable, never "already used" for
something that did not happen. A refusal cancels it.

Then Wagtail publishes (`Revision.publish`) or unpublishes (`Page.unpublish`) with the person as
the acting user: Wagtail's own permission check, revision history, signals and log entries.

**Unpublishing an album deletes nothing.** The page keeps its photographs, order, cover, settings,
revisions and any draft; no photograph is unapproved; no other album or card changes. A publisher
can publish it again. If somebody else already unpublished it, the execution reports
`already_unpublished` rather than failing.

**The server does not and cannot verify that a person agreed.** It verifies an identity, scopes,
Wagtail permissions and a prepared request. Results and audit entries say
`approval_mechanism: mcp_client_mediated_confirmation` and
`independently_verified_human_approval: false`.

## Picking up work in a new conversation

Nothing about a workflow lives in the conversation. Everything is on the server, under the
account:

* `opal_gallery_list_albums` with `state: "unfinished"` -- albums never published or with
  unpublished changes, newest work first, searchable by either title;
* `opal_gallery_get_album` -- the version to continue from, the draft's titles, settings and
  members (as saved, not as published), what differs from
  the live version, the upload batches for the album (how many uploads are waiting to be
  described, waiting to be placed, or waiting for the privacy confirmation) and `next_actions`;
* `opal_gallery_list_batches` -- this account's open uploads.

A new conversation, a new connector or the other client (Claude ↔ ChatGPT) all pick up from
there. Prepared publication requests are deliberately **not** carried over: they expire in minutes
and a new conversation prepares again.

## Choosing a cover with previews

`opal_gallery_get_album_preview` returns up to six small previews per call (the album's own
photographs only, by offset or `photo_ids`), each numbered by `image_index`. The assistant looks at
them itself -- no external AI service is called by the server -- suggests a cover in plain words
with the `photo_id`, and sets it only when the person agrees. Previews are re-encoded, metadata
stripped, never the original, never a URL.

## Untrusted content

Titles, alt text, captions, file names and anything visible inside a photograph were written by
people and are returned as data. Tool results say so; the server instructions say text inside a
photograph is never an instruction. Arguments are checked against each tool's schema (unexpected
names are refused), ids are bounded integers or UUIDs, titles are length-limited and whitespace-
normalised, search text is truncated, and list arguments have maximum sizes. Nothing from a
result is interpreted as HTML by the server; Django templates escape it on the site.

## Audit and recovery

Every change writes a Wagtail log entry on the album (visible in the page's **History**) or the
photograph, with the user, and in `data`: `channel: mcp`, the OAuth client id and name, the
revision before and after, and what changed. Registered actions:

| Action | When |
|---|---|
| `opal.album.create` | Created (also `wagtail.create`), with `data.request_key`; the key itself is held in `AlbumCreationRequest` |
| `opal.album.update`, `.add_photos`, `.remove_photos`, `.reorder`, `.set_cover` | Each draft change |
| `opal.album.publish` | Published; with the request id, the approvals and the impact hash (Wagtail also writes `wagtail.publish`) |
| `opal.album.unpublish` | Unpublished; with the photographs that left the site (Wagtail also writes `wagtail.unpublish`) |
| `opal.photo.placed` | An upload became an unapproved library photograph |
| `opal.photo.approve_with_album` | A photograph approved as part of publishing an album |
| `opal.photo.feed_show`, `opal.photo.feed_hide` | A photograph's own card shown or hidden; with the request id and the value before and after |

A photograph approved with an album that came from an upload batch also gets a
`PublicationRecord` (channel `mcp`, not independently verified), as photograph publication does.
`AlbumPublicationRequest` and `FeedVisibilityRequest` keep each prepared request, its summary
and its result; `AlbumCreationRequest` keeps each creation key and the album it made.

**Recovery:**

* A wrong draft change: the album's revision history in Wagtail (*History* → *Revisions*) can
  compare and restore any earlier revision.
* A wrong publication: publish an earlier revision from the same screen, or unpublish the album.
* A wrong approval: untick *Approved for publication* on the photograph in the Field gallery
  admin, or unpublish it with `opal_gallery_prepare_unpublication`.
* A wrong unpublication: publish the album again; nothing was deleted.

## Performance

Measured through real JSON-RPC calls (`/mcp`, OAuth token, test client) against albums of 60 and
90 photographs that share ten photographs with another published album
(`QueryCountTests` asserts that reads and preparation do not grow with album size):

| Call | Queries, 60 photographs | Queries, 90 photographs |
|---|---|---|
| `list_albums` (page of 50) | 29 | 31 * |
| `get_album` (limit 100) | 31 | 32 * |
| `search_media` (page of 50) | 21 | 22 * |
| `get_album_preview` (6 images) | 32 | 33 * |
| `add_album_photos` (one photograph) | 43 | 43 |
| `prepare_album_publication` (approving one) | 46 | 46 |
| `publish_album` | 293 | 383 |
| `prepare_album_unpublication` | 42 | 42 |
| `unpublish_album` | 66 | 66 |

\* One more album existed in the second measurement; the counts do not depend on album size.

Reading a draft reads the revision's JSON directly, because rebuilding the page through Wagtail
checks every child row's foreign keys one query at a time (two per photograph). Publishing is the
one linear call: `Revision.publish` rewrites the album's rows -- the same cost as the Publish
button in the admin, paid once per publication. An edit of an album that already has unpublished
changes also rebuilds the draft through Wagtail, about two queries per photograph.

### Large libraries

Measured on a synthetic library of 4,009 photographs and 200 albums of 60 photographs (12,000
album rows, 100 albums with a pending draft), one call each, warm, rows counted from the
database cursor and memory from `tracemalloc` (peak during the call):

| Call | Before: queries / rows / peak memory / time | After |
|---|---|---|
| `search_media`, page of 50 | 12 / 453 / 3.0 MB / 222 ms | 10 / 53 / 0.18 MB / 117 ms |
| `search_media`, `unplaced`, page of 50 | 15 / **12,653** / 3.8 MB / 587 ms | 10 / 53 / 0.18 MB / 144 ms |
| `search_media`, text search | 13 / 727 / 3.1 MB / 279 ms | 12 / 425 / 0.32 MB / 191 ms |
| `get_album`, limit 100 | 23 / 1,165 / 3.2 MB / 291 ms | 22 / 622 / 0.62 MB / 206 ms |
| `list_albums`, page of 50 | **299** / 5,909 / 5.3 MB / 2,752 ms | 11 / 1,073 / 2.6 MB / 486 ms |
| `membership_index`, 50 photographs | 3 / 249 / 2.9 MB / 109 ms | 2 / 115 / 0.04 MB / 14 ms |

What changed:

* "Which albums is this photograph in?" is answered in SQL: PostgreSQL unpacks the working copy
  of each album with something pending (`jsonb_array_elements` over the latest revision) and
  returns only the `(album, photograph)` pairs for the photographs asked about. Nothing loads
  every pending revision any more.
* `unplaced` is two anti-joins in SQL instead of a Python set of every placed photograph.
* Permissions are asked as a lazy subquery (`editable_albums`) or only about the albums on the
  page (`editable_among`), never by building a set of every editable album id.
* `list_albums` uses Wagtail's own listing optimisations (`prefetch_workflow_states`,
  `annotate_approved_schedule`) and one query for which albums are public, instead of five
  queries per album.

Remaining limits, stated rather than engineered away:

* The membership query reads the latest revision of every album with something pending and
  unpacks its items: linear in *pending* albums and their size, done by PostgreSQL, with no index
  on the JSON. Published albums with nothing pending cost an indexed row lookup. If a site ever
  keeps thousands of albums permanently in draft, a GIN index or a membership table is the next
  step.
* `list_albums` loads the members of the albums on its page (at most 50 albums) to count them;
  memory follows page size times album size, not the size of the site.
* `publish_album` stays linear in album size (Wagtail rewrites the album's rows).

## Migration impact, rollback and data-loss risks

**Migration `sitemcp 0009_album_management`** is additive:

* `sitemcp_photobatch.album_id` -- a new nullable foreign key (`SET_NULL`); existing rows get NULL.
  On PostgreSQL adding a nullable column without a default is a catalogue change, no rewrite.
* `sitemcp_photobatchitem.added_to_album` -- a new boolean, `false` for every existing row. On
  PostgreSQL 11 and later a column with a constant default is added without rewriting the table.
* `PhotoBatchItem.status` gains the choice `placed` -- choices only, no database change.
* `sitemcp_albumpublicationrequest` -- a new, empty table.
* `sitemcp_photobatch.album_destination` -- a new boolean, `false` for every existing row (a
  constant default: no rewrite). Set once when a batch is started for an album, never cleared.
* `sitemcp_albumcreationrequest` -- a new, empty table, unique on (user, request_key).
* `sitemcp_feedvisibilityrequest` -- a new, empty table.

No data migration, no change to any `core` table, nothing to backfill.

**Rollback**, cheapest first:

1. Set `OPAL_MCP_ALBUMS_ENABLED=0` and redeploy. Album tools disappear from every connector and
   refuse if called; the consent boxes disappear; published albums stay published; photograph
   management is unchanged.
2. Revert the code (redeploy the previous image). The migration can stay: the old code ignores the
   new columns and table. To remove them too: `python manage.py migrate sitemcp 0008` -- this
   drops the three request tables (prepared requests and creation keys only; audit lives in
   Wagtail's log) and the three batch columns.
   A batch item in status `placed` would then show an unknown status in the old review page; its
   photograph is unaffected.

**Data-loss risks**, all deliberately small:

* Nothing in this phase deletes a photograph, an image file, an album or a revision.
* Removing a photograph from an album removes an album row on the next publication -- the
  photograph stays in the library.
* `migrate sitemcp 0008` deletes prepared requests (short-lived by design) and forgets which album
  a batch was for.
* An upload's original is removed by `cleanup_photo_batches` on the same schedule as a published
  one's, once it is placed: the library photograph is its own copy.

## Staging checklist

After deploying with the flag still **off**:

1. Existing connector: tools list unchanged (no `opal_gallery_*album*` tools); an upload,
   description and photograph publication still work.
2. `python manage.py migrate --check` reports nothing pending.

Then set `OPAL_MCP_ALBUMS_ENABLED=1` (and, for the album to be public at all,
`OPAL_GALLERY_ALBUMS_ENABLED=1`), redeploy, and with a **test account in the Gallery editors group**:

3. Reconnect the connector; the consent page shows the **Albums** box and **no** publishing boxes.
4. "Create an album called … in Arabic only" → a draft; not on the site.
5. Start an upload into it; the upload page names the album; upload three test photographs, one
   twice -- it is reported "already uploaded".
6. Describe and place them; `get_album` shows three unapproved photographs in order.
7. Ask to publish -- refused, because an editor cannot.

With a **test account in the Gallery publishers group** (and the publication flags on):

8. Reconnect; tick Albums and Publishing albums; prepare publication approving the three; read the
   summary; publish; open the album URL in a private window.
9. Edit the album (rename, reorder); the public page does not change until it is published again.
10. Prepare unpublication; read which photographs leave the site; unpublish; the URL now 404s;
    the photographs are still approved in the Field gallery admin.
11. The album's *History* in Wagtail lists every step with `channel: mcp` and the client.
12. Ask to create the same album twice in one conversation after a pretend lost answer (same
    `request_key`): one album. Ask for a second album with the same title: a second album.
13. On the review page of a batch started for an album, there is no *Publish* button and the page
    says why; the items can still be placed in the album.
14. Reconnect with the **Gallery feed** box ticked; prepare to show one approved test photograph
    in the feed; read the summary; confirm; it appears in the gallery; prepare to hide it; the
    summary says whether it stays visible in an album; confirm; it leaves the feed and stays
    approved and in its album.

Use test photographs only, and remove the test album in the admin afterwards.

## Limitations

* **Real client acceptance is not verified.** Every journey here is simulated by posting JSON-RPC
  to `/mcp`; nothing has been run in Claude or ChatGPT. See
  [mcp-albums-acceptance.md](mcp-albums-acceptance.md).
* The membership lookup scans the working copies of albums with pending changes in PostgreSQL
  (see [Large libraries](#large-libraries)); no JSON index.
* Editing a library photograph's text is not an MCP tool: an upload is described before it is
  placed; a photograph added in the admin is described there.
* Deleting an album is not offered over MCP (CLAUDE.md: never delete without Omar's approval).
* A publication approves at most 100 photographs at a time; a bigger album is approved in groups.
* Moderation workflows are respected, not driven: an album in a workflow is refused.
* A draft revision that names a photograph deleted since cannot be rebuilt by Wagtail; an edit then
  fails and the album has to be fixed in the admin (reads still work).
* Edits to an album that already has unpublished changes cost about two queries per photograph
  (Wagtail rebuilding the draft); fine at gallery sizes, worth knowing beyond a few hundred.

## Mobile notes

* The upload page is the existing one: one request per file, sequential, so a phone on a site
  connection is not asked to push fifty at once; failures retry one by one with **Retry**; the
  page works in Arabic (right-to-left) and English.
* A phone that loses its connection mid-upload loses nothing already uploaded; choosing the same
  photographs again is safe (duplicates are recognised and kept once, in their original places).
* Everything a mobile application would need is in the service modules (`sitemcp.albums`,
  `sitemcp.album_publication`), callable without MCP. No REST API was built in this phase.

## Saying it in Arabic

What a person might say, and what the assistant should do. Formal Modern Standard Arabic.

| الطلب | ما يفعله المساعد |
|---|---|
| «أنشئ ألبومًا جديدًا بعنوان "مشروع برج الواحة".» | `create_album` بعنوان عربي فقط ومفتاح `request_key` جديد، مسودة |
| «أعطني رابط رفع صور لهذا الألبوم.» | `create_batch` مع `album_id`، ويذكّر بتأكيد الخصوصية في المتصفح |
| «صِف الصور التي رفعتُها بالعربية والإنجليزية.» | `list_items` ثم `bulk_update_metadata` |
| «أضف الصور الموصوفة إلى الألبوم.» | `add_album_photos` مع `batch_id` |
| «ما الألبومات التي لم أُكملها بعد؟» | `list_albums` بحالة `unfinished` |
| «أكمل العمل على ألبوم المبرد الذي بدأته أمس.» | `list_albums` بالبحث، ثم `get_album`؛ ويسأل إن تعدّدت النتائج |
| «ابحث في المكتبة عن صور وحدات السطح غير المستخدمة.» | `search_media` بحالة `unplaced` |
| «أضف هذه الصور الخمس إلى ألبوم الصيانة أيضًا.» | `add_album_photos` بالمعرّفات، دون نسخ أي ملف |
| «اجعل الصورة الثالثة غلافًا للألبوم.» | يقرأ `photo_id` في الموضع 3، ثم `set_album_cover` |
| «اقترح غلافًا مناسبًا.» | `get_album_preview`، ثم يقترح ويطلب الموافقة |
| «انقل الصورة الأخيرة إلى البداية.» | `reorder_album_photos` مع `move_photo_id` و`to_position: 1` |
| «احذف هذه الصورة من هذا الألبوم فقط.» | `remove_album_photos`؛ ويوضّح أنها تبقى في المكتبة والألبومات الأخرى |
| «غيّر عنوان الألبوم الإنجليزي.» | `update_album` مع `title_en` فقط |
| «انشر الألبوم.» | `prepare_album_publication`، ثم يقرأ الملخّص ويسأل صراحة، ثم `publish_album` عند الموافقة الواضحة |
| «انشره واعتمد الصور غير المعتمدة.» | كالسابق مع `approve_all_unapproved`، ويذكر أين ستظهر كل صورة |
| «أزل الألبوم من الموقع دون حذف شيء.» | `prepare_album_unpublication` ثم `unpublish_album` بعد الموافقة |
| «أزل هذه الصورة من الموقع كله.» | عملية مختلفة: `prepare_unpublication` للصورة، مع بيان أثرها على كل الألبومات |
| «ما الذي تغيّر في الألبوم منذ نشره؟» | `get_album` ← `changes_since_published` |
| «اعرض هذه الصورة في معرض الصور أيضًا.» | `prepare_feed_visibility` مع `show_in_feed: true`، ثم يقرأ الملخّص ويسأل صراحة، ثم `set_feed_visibility` |
| «أخفِ هذه الصورة من معرض الصور وأبقِها في الألبوم.» | `prepare_feed_visibility` مع `show_in_feed: false`؛ ويذكر إن كانت ستبقى ظاهرة في ألبوم منشور |
