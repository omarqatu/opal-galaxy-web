# Upload batches for the Field gallery

How photographs get from someone's phone to the gallery, and what stops them getting there by
accident. This is the first half of the Site MCP work: the pipeline itself. The MCP tools that
drive it from Claude or ChatGPT come next, and they call into exactly this.

## The shape of it

```
new batch  ->  privacy notice  ->  upload  ->  describe  ->  review  ->  approve  ->  gallery
              (confirmed,                      (scheduled   (a person   (a person
               recorded)                        command)     edits)      decides)
```

A batch holds up to 50 photographs and its upload link lasts 24 hours.

## What is private, and why

Uploaded photographs live in `DATA_DIR/private/batches/<batch-uuid>/`, which is **outside
`MEDIA_ROOT`**. That is the whole mechanism:

* `core.views.media` serves `MEDIA_ROOT`. A file that is not under it has no public URL.
* No Wagtail `Image` exists for a pending photograph, so no rendition can be generated and nothing
  appears in the images listing, search or sitemap.
* One view, `sitemcp_item_file`, reads these files. It requires a signed-in user with gallery
  permissions who either owns the batch or may approve photographs, and it answers with
  `Cache-Control: private, no-store`.

A Wagtail `Image` and a `FieldPhoto` are created **only** when a person approves an item.

## The privacy notice

**Nothing in this project inspects photographs for faces, vehicle plates or personal information.**
That was deferred. The uploader prepares photographs before uploading them, and the notice says so
in English and Arabic.

The confirmation is enforced on the server, for every file, in `PhotoBatch.upload_allowed`. A
request that skips the page is refused with 409, so the page is a courtesy and the check is the
control. What was agreed is recorded: the user, the moment, and the notice version. The text for
every released version stays in `sitemcp/privacy.py`, so a stored version can always be rendered
again — change the wording by adding a version, never by editing one.

A privacy confirmation is not a publication approval. They are separate records, made by possibly
different people at different times.

## On the way in

Each file is decoded as an image (a file that merely claims to be a JPEG is refused), its EXIF
orientation is applied to the pixels, and it is rebuilt as a new image so that **no** metadata
survives — not EXIF, GPS, maker notes, colour profiles or comments. Stripping tags by name would
leave whatever the next camera firmware invents; starting from a blank image leaves nothing. A
photograph taken at a customer's premises carries their coordinates, so this matters.

Exact duplicates are detected by SHA-256 of the stored bytes, per batch, by a database constraint.

## Describing photographs

```bash
python manage.py process_photo_batches          # schedule this
python manage.py process_photo_batches --limit 20 --batch <uuid>
```

Each item is locked with `select_for_update(skip_locked=True)`, so two runs never describe the same
photograph. Items move `pending -> ready` or `pending -> failed`, and only `pending` is picked up:
an interrupted run leaves work for the next one rather than half-finished state.

A description failure is not a photograph failure. The file stays, the person writes the text by
hand on the review page, and the item is still publishable.

`OPAL_AI_PROVIDER` chooses the provider:

* `mock` (default) — clearly labelled placeholder text, no network call, no cost. Staging work is
  never blocked on API access.
* `gemini` — refuses to run unless `OPAL_AI_EXTERNAL_PROCESSING=1`, which needs **Opal's written
  approval**. A configuration default must not be able to grant that, so the refusal is in the
  constructor.

The prompt forbids stating brands, models, capacities, refrigerants, locations, customer names and
technical specifications, treats any text inside a photograph as untrusted data, and may choose only
among the gallery categories that already exist. A suggested category that does not exist is
discarded with a warning rather than created.

Every suggestion is editable, and what a person typed is what gets published.

## What may be published

Being `ready` is not enough. `PhotoBatchItem.publication_blockers()` returns every reason a
photograph cannot go on the site, and it is the model, not the page, that decides — so the MCP
tools, the review page and any future caller all meet the same rule.

A photograph may be published when:

* its batch is open, and the privacy confirmation has been given;
* it is **ready** — not pending, failed, rejected or already published;
* the uploaded file is still in private storage;
* it has a **title and alt text in both languages**, each long enough to be a description
  (3 characters for a title, 10 for alt text);
* no field holds **placeholder text** from the mock provider — captions included;
* the Arabic fields actually contain Arabic.

Captions are optional — a photograph can stand without one. Titles and alt text are not. Alt text
is what a blind visitor is given instead of the photograph, and a placeholder alt attribute is
worse than an empty one: it tells a screen reader the image has been described when it has not.
The Arabic check exists because without it the English gets pasted across and the site ships a page
that claims to be bilingual and is not.

Captions are optional to *have* but not optional to *fake*: a caption is published verbatim under
the photograph, so generated filler there is as public as filler in a title. The mock writes no
caption at all, and a caption left over from an older placeholder blocks publication until it is
cleared or replaced.

A **failed** item is not a failed photograph. The description failed; the file is fine. Writing the
text by hand and saving moves it to `ready`, and only then can it be published — "ready" has to
mean the same thing wherever it is read, so nothing publishes straight from `failed`. Both the
review page and `opal_gallery_update_metadata` make that transition.

## Approving

Publication happens in one method, `PhotoBatchItem.publish`, called from one place, the review page,
behind `core.approve_fieldphoto`. There is no tool and no background job that publishes.

It is a **two-step** action. Choosing "Publish selected" or "Publish all eligible" shows a
confirmation screen listing how many photographs will be published, how many are excluded and
exactly why, with confirm and cancel. The approval is bound to the items **and to a fingerprint of
their text** as that screen showed them, so:

* a photograph that finished being described a second later is not swept in;
* a photograph whose text changed in between is refused rather than published on the strength of a
  screen nobody read.

Everything is re-checked inside the publishing transaction, against the locked row — not against
the copy the request started with. The batch row is locked first and the item second, the same
order uploads take them in, so a cancellation arriving at the same moment resolves one way or the
other and the two can never deadlock.

Saving metadata is guarded the same way. Each row on the review page carries a version of the text
it was rendered with; if the stored row has moved on — another reviewer, or an MCP tool — that row
is skipped and reported rather than silently overwriting their work. `opal_gallery_list_items`
returns the same version, and `opal_gallery_update_metadata` accepts it for the same purpose.

It is idempotent: the row is locked, and a second call returns the `FieldPhoto` the first one made.
Two reviewers clicking at once cannot both publish. It reuses the `FieldPhoto` that
`core.photo_for_uploaded_image` creates when the image lands in the Field gallery collection,
rather than adding a second record for the same file.

A newly published photograph is never featured and never on the home page. Someone decides that
afterwards, in the existing gallery admin.

## The audit record

`PublicationRecord` is written at the moment of approval and holds what was published, by whom,
and which privacy confirmation allowed it — copied in, not referenced. Batches are temporary and
get cleaned up; this is not. The link to the `FieldPhoto` is `SET_NULL` so the record survives the
photograph being withdrawn.

## Retention

```bash
python manage.py cleanup_photo_batches [--dry-run]     # schedule this daily
```

| What | Kept for |
|---|---|
| The original of an approved photograph | 7 days (the published copy is in Wagtail Images) |
| The original of a rejected photograph | 7 days |
| A batch nobody came back to | 30 days |
| A completed batch's record | 180 days |
| `PublicationRecord` | the life of the photograph; never cleaned up here |

## Batch lifecycle

A batch is **open** while it is `draft`, `uploading`, `processing` or `review`. Once it is
`completed` or `cancelled` it is frozen: no upload, no metadata edit, no retry, no rejection and no
publication, through the browser or through MCP. Closing a batch is the one irreversible thing a
person can do to it, so it has to mean it.

Two things are protected regardless: a **published** item cannot be rejected or removed from a
batch. Rejecting it would not take it off the site — it would only leave the record disagreeing
with what visitors can see.

## Languages

The batch pages carry their own language switch, honoured through `?lang=`, remembered in the
session. The public site takes its language from the URL and the Wagtail admin from the user's
profile; neither fits here, because the person uploading on site is often not the person whose
profile is set to English.

Everything is translated: headings, buttons, status labels, validation messages, the publication
confirmation and the batch summary. The strings live in `locale/ar/LC_MESSAGES/django.po`, the
project's existing catalogue. The privacy notice itself is always shown in **both** languages
whatever the interface language, because it is what someone is agreeing to.

Note that `{# … #}` only comments out a single line in Django. Use `{% comment %}` for anything
longer, or it renders to the page — which is how a note about `object-fit` once appeared above a
photograph.

## Permissions

| Action | Needs |
|---|---|
| Create a batch, upload | `core.add_fieldphoto` + Wagtail "add image", and ownership of the batch |
| Review, edit metadata, reject | the above, or `core.approve_fieldphoto` |
| Publish | `core.approve_fieldphoto` |

Uploading is owner-only: a batch is one person's working space. Reviewing is not, because the
person who photographs a site is usually not the person allowed to approve publication, and
requiring them to be the same would either block approvals or push people into sharing accounts.
