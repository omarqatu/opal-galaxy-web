# Gallery albums

A group of field photographs under one title, with a public address of its own. Built on P1's
split between *approval* and *feed listing*: an album shows photographs that are approved, and
whether any of them also has a card of its own in the gallery is a separate question that albums
never answer for it.

This page covers PR1 — the models, the rules and the services. The public gallery, the Wagtail
admin experience, album-scoped upload and MCP compatibility follow in PR2–PR5, and the feature
is off until all five have passed acceptance.

## What an album is

A Wagtail page (`core.GalleryAlbumPage`) living only under the gallery page, and an ordered list
of placements (`core.GalleryAlbumItem`) pointing at `FieldPhoto` rows.

| It has | It deliberately has not |
|---|---|
| Bilingual title, shared slug, category | A description |
| Ordered photographs, a cover | A project, customer or location |
| Featured, home page, gallery ordering | A date or any technical specification |
| Draft and published states | Anything that identifies a client |

The client shares a group of photographs under one title. The model says that and nothing more.

### A page, not a snippet

Everything below would otherwise have to be built and maintained:

| | From the page tree, free |
|---|---|
| `/gallery/<slug>/` and `/ar/gallery/<slug>/` | One slug, two addresses, no routing code |
| Slug uniqueness and auto-suffixing | Wagtail enforces it per parent |
| A permanent redirect when a slug changes | `WAGTAILREDIRECTS_AUTO_CREATE`, already installed |
| Drafts, revisions, preview | Native |
| Editor vs publisher | Wagtail page permissions, not a second scheme |
| Audit trail | The Wagtail admin log |

**Albums live only under the gallery page.** `subpage_types` can only say "under a content page",
so `can_create_at()` narrows it to `kind == "gallery"` and `can_move_to()` applies the same rule
to the move view — guarding creation alone would leave the other door open.

## Visibility

Four predicates in `core/visibility.py`, each named for the question it answers. The ambiguity
between them is where the bugs live, so none of them is called just "visible".

| Predicate | Means |
|---|---|
| `is_in_feed(photo)` | Has a card of its own: approved **and** `show_in_feed` **and** not archived |
| `is_available_for_placement(photo)` | May be shown inside an album: approved **and** not archived |
| `is_visible_anywhere(photo)` | A visitor can see it **at all**: in the feed, or in a public album |
| `is_on_homepage(photo)` | Actually in the home page selection right now, not merely requested |

`is_publicly_visible` is kept as an alias of `is_in_feed`, which is what every caller written
before albums meant by it.

**An album is public** when all of these hold — each has been got wrong by somebody somewhere,
so each is checked by name:

- the feature flag is on;
- the page is `live`;
- it is not behind a view restriction, on itself or on any ancestor;
- it has at least one eligible photograph.

`albums_showing(photo)` checks the photograph's own eligibility **first**. Without that it would
match "an album with some eligible photograph that also lists this one", which is true of a
withdrawn photograph sitting in an album that still has others — reporting a photograph nobody
can see as publicly placed. A test pins it.

## The cover: one source of truth

`GalleryAlbumItem.is_cover`, and nothing else. There is no second field on the album pointing at
a chosen item, and the reason is not tidiness:

- a foreign key **cannot point at an inline item that has not been saved yet**, which is the
  state every item is in while an editor is building an album;
- it would **dangle** the moment that item is removed, needing cleanup on every removal;
- a flag on the child **travels inside the revision**, so preview and drafts work with no extra
  code, and survives reordering.

Resolution, in order: the ticked item if its photograph is eligible → the first eligible item in
display order → none, which means the album is not public.

It is **deterministic even if two items were somehow ticked** (the first in order wins), so a
listing and a detail page can never disagree about which photograph fronts an album. Validation
stops it happening in the admin; a partial unique index was considered and rejected, because
modelcluster writes child rows in an order that can transiently hold two, and a partial unique
index cannot be deferred in PostgreSQL.

## The photograph count is not stored

It is annotated: `Count("items", filter=<eligible>)`, one join on a page of cards.

A stored count would be a second source of truth needing correct invalidation on every operation
that changes a photograph's visibility — approval, withdrawal, archiving, replacement, removal
from an album, archiving of an album — and getting one of those wrong shows a visitor
"12 photographs" over an album holding three. It will be reconsidered only if measurement, not
intuition, says the annotation costs something.

**Measured:** the feed takes **three queries whatever it contains** — Wagtail's view-restriction
lookup, one for albums with counts, one for photographs. Three albums, nine albums, or one album
of sixty photographs: three. Pinned by `QueryCountTests`.

## Drafts

Membership, order and cover are `ParentalKey` children, so they live inside the page revision. A
draft edit changes nothing a visitor sees until the revision is published.

**The album form never exposes a photograph's global flags.** `approved_for_publication` and
`show_in_feed` live on `FieldPhoto`, which is not versioned; a field for either on the album form
would make saving a *draft* change the live site immediately. Changing standalone visibility is a
global action on the asset, with its own place and its own permission.

Every single-album service works in Python over `album.items.all()` rather than querying, because
a revision's items exist in memory and not in any table. That is what makes preview show the
draft rather than what is published.

## Empty albums

**Publication is refused** when an album has no eligible photograph. The check fires on the save
that turns a page live, which covers every publication path there is — the admin's Publish,
publishing a revision, and the scheduled publisher all set `live` and call `save()`, and
`Page.save()` calls `full_clean()`. Drafts may be as incomplete as the editor likes.

**When the last eligible photograph is withdrawn** from an album that is already live:

| | |
|---|---|
| Gallery feed | Leaves it |
| Home page cards | Leaves it |
| Sitemap | Leaves it *(PR2)* |
| Its URL | **Stays**, with a localized empty state and `noindex` *(PR2)* |
| The Wagtail page | **Not** unpublished automatically |
| When a photograph becomes eligible again | Comes back everywhere, by itself |

The page is not unpublished because that is an editorial act and must not be a side effect of
withdrawing a photograph. Its URL keeps working because it may have been shared in WhatsApp, and
a 404 serves nobody. And the publication check deliberately does not fire on an already-live
page: refusing every later save would leave the one page nobody could repair.

## Placements never change the asset

Adding an existing photograph to an album changes **nothing** about it — not approval, not the
feed flag, not featured, not the home page settings. Removing it from an album deletes nothing.
`on_delete=PROTECT` means a photograph in use cannot be deleted out from under an album, and
`UniqueConstraint(album, photo)` means it cannot be added to one album twice.

P1's file immutability already covers album assets, because it follows **approval** rather than
the feed. An approved photograph kept out of the feed — the normal state of an album asset — has
had an immutable file since P1.

## Migration and rollback

`core 0025` creates two tables and reads or writes nothing else. No `FieldPhoto`, no Wagtail
image, no publication or unpublication record is touched, and the feature flag is off, so
applying it changes nothing a visitor or an editor can see.

**Reversing** drops both tables. For a database where albums exist that loses the pages, their
titles, their membership and their order, and the page revisions of the deleted pages. **No
photograph and no image file is touched** — an album only ever pointed at assets. Take a database
backup before reversing once albums have been created; there is nothing to export afterwards
that would bring them back.

## The feature flag

`OPAL_GALLERY_ALBUMS_ENABLED`, default **false**. With it off there are no public albums at all:
`public_albums()` is empty, `is_visible_anywhere` collapses to `is_in_feed`, the feed and the
home page are photographs only, and every MCP tool answers exactly as it did before albums
existed. Drafts can still be built in the admin.

It stays off until PR1–PR5 have all passed acceptance, including album-scoped upload and MCP
compatibility.
