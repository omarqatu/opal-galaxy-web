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


---

# The public gallery (PR2)

## Routes

| | English | Arabic |
|---|---|---|
| The feed | `/gallery/` | `/ar/gallery/` |
| One album | `/gallery/<slug>/` | `/ar/gallery/<slug>/` |

One slug, two addresses. `Page.url` returns the one for the **active language**, which is
i18n_patterns doing its job and not an accident — code that builds a URL outside a request has
to say which language it means.

## The feed

Three kinds of thing on one page, all of them cards:

- **album cards** — cover, title, photograph count on the cover, category under it; the whole
  card is one link to the album's page, never into the viewer, because an album is a place to go
  rather than a picture to enlarge;
- **standalone photograph cards** — exactly the markup they always had;
- nothing else. **An album of forty photographs is one card**, and its contents get no cards of
  their own.

Filters, in two rows: **All / Albums / Photos**, then the existing categories — whose "All
photos" becomes **"All categories" / "جميع التصنيفات"** once albums are on, because the row
below is about categories and the row above it is the one about photographs. The Arabic takes a
message context of its own: the products menu already says "All categories" and renders it
"جميع الفئات", and neither should be made to read oddly for the sake of a shared string. They combine
(`?category=lifting&type=albums`), `All` carries no parameter so the plain address still means
the whole gallery, and an unknown `type` falls back to everything. On a phone each row scrolls
sideways rather than wrapping into a wall of pills.

Pagination counts **cards**: 24 per page as before, so twenty-five albums of three photographs
are two pages and not nine.

A category is offered when a photograph **or an album** uses it. Before PR2 the filter asked
only about photographs, which would have hidden a category that only albums used.

### Getting back

An album link carries the filters the visitor arrived with (`?from=category%3D…%26type%3D…`), and
the album's breadcrumb and its empty state carry them back. Anything that is not a `category`,
`type` or `page` parameter is ignored.

## Titles in either language

One title is enough, in whichever language the client wrote it. Being made to produce the other
before anything can be saved is how an English placeholder ends up on the Arabic site.

- Wagtail's own `title` is **not on the form**. It is filled from the bilingual pair, so an
  editor fills one box (or two) rather than three, and the title Wagtail keeps for the page tree
  cannot drift from the ones the site shows.
- The **slug prefers the English title** even when the page title came from the Arabic one: it
  is shared by both addresses, and ASCII travels better through the places these links get
  pasted. With no English title Wagtail's own behaviour stands, and the slug is the Arabic title
  — which works, and which an editor can replace by hand.
- `display_title()` falls back **in both directions**. `core.i18n.tr` falls back Arabic→English
  only, which is right for copy that is always written in English first; an album may be Arabic
  only, and an English page with an empty heading is worse than one showing the Arabic title.
- No title at all is refused, naming `title_en` — a box the editor can see — rather than
  Wagtail's `title`, which they cannot.

## Emptying a published album

Publication is refused when there is nothing eligible to show, on every path. Since PR2 that
includes **publishing a revision that removes the last photograph**: Wagtail validates a page in
`save_revision`, so the editor is stopped when they save rather than discovering it at publish
time, and the live album keeps showing what it was showing.

The rule distinguishes two things that look alike:

| | |
|---|---|
| A photograph was **withdrawn** elsewhere and the album emptied by itself | Allowed to stay live, and to be saved and edited |
| **This publication** is what empties it | Refused |

It is decided by reading the **live rows** rather than the page in hand, which during a publish
holds the revision being published. Swapping every photograph in one edit is fine — the album is
not empty when it is saved.

## Performance, measured on rendered pages

Service-level query counts were not enough, and said so: they never touched `item.photo`, so
they could not see the fan-out that showed up the moment a page was actually rendered.

| Page | Before | After |
|---|---|---|
| Gallery, 3 albums → 12 albums | 61 → **160** | 32 → **32** |
| Gallery, 12 albums + 40 standalone photographs | — | **30** |
| Gallery, page 2 of the same | — | **34** |
| Album page, 3 → 30 photographs | 39 → **147** | 33 → **33** |
| Home page, 2 → 8 cards | 58 → **88** | 53 → **53** |
| Home page, 80 cards asking for 8 slots | — | **bounded to 8 rows** |

Three changes did it.

**The feed prefetches each album's cover** — its items, the photograph, its image and that
image's renditions — with the albums rather than one album at a time.

**`eligible_items` bulk-loads photographs** for any caller that did not prefetch, in two queries
whatever the album's size. Reading `item.photo` one item at a time is a query each, and with the
image and renditions behind it an album of thirty cost over a hundred.

**The page is chosen in the database.** `card_index()` unions the albums and the photographs into
`(kind, pk, …)` rows the database can order, so `Paginator` takes `LIMIT 24` — and then only
those twenty-four rows are fetched as objects. The home page does the same with `LIMIT 8`:
`card_index(on_homepage=True)` narrows, orders by `home_order` and limits **before** anything
is hydrated. It used to build every card in the gallery and keep the first eight, which gave
the right eight and read the whole site to do it.

`BoundedReadTests` is the guard, and it checks something a query count cannot: every statement
that fetches album or photograph rows must carry a `LIMIT` no larger than the page, or name its
rows by id in a list no longer than the page. Eight queries that each read the whole table cost
the same number of round trips and all of the memory. Building every card and slicing the list
afterwards gave the same page and read every photograph on the site to do it; the gallery has
always paginated in SQL and `test_gallery_is_paginated_and_reads_one_page_at_a_time` says so.

Two details of the union are worth knowing, because both cost a debugging session:

- each branch needs `order_by()` with nothing in it. Pages carry a default ordering and the
  album branch carries `DISTINCT`, and PostgreSQL then requires the ordering columns in the
  `SELECT`, which Django duly adds — leaving the two sides with different column counts;
- the album branch must not carry the count annotation either, for the same reason. The count
  belongs to a card, not to an index row, and is fetched for the page's albums alone.

The ordering ends with **`card_kind`**. An album and a photograph are rows in different tables
and can hold the same primary key, so two cards agreeing on sort order, date and id would
otherwise come back in whatever order the database felt like — which can differ between one
page of a listing and the next, and would move a card between pages as a visitor paged through.
A union orders by column position, so the clause ends in `1`; a test asserts that rather than
looking for the name, which is also a selected column.

`RenderedQueryCountTests` asserts the counts **do not grow with the content**, which is the
property worth keeping. The absolute numbers include the whole page's chrome — navigation,
brands, categories, contact settings — and will move for reasons that have nothing to do with
albums.

## Sitemap

Published albums are listed in both languages with their hreflang pairs. Left out: drafts,
albums behind a view restriction, albums with no eligible photograph, and — while the flag is
off — all of them. They sit a level below the pages the sitemap used to walk, so they are
collected from `public_albums()` rather than from the home page's children.

## The empty state

An album that is live and has lost every photograph keeps its address, says so in the visitor's
language, offers a way back to the gallery, and carries `noindex`. It is in no listing and no
sitemap. It is not unpublished, and it comes back by itself when a photograph becomes eligible
again.


## Curating an album in the admin

A snippet chooser shows an icon and a title. For a category that is right -- a category is its
name. A photograph is not its name: "Midea 5 ton" is true of a great many of them, and an album
of nine was nine identical grey icons over nine lines of text. `core/choosers.py` puts the
picture in both halves of the chooser, the modal that lists them and the field that holds the
one already chosen, and adds the category and the visibility state to the modal's rows.

The state is there because approval is what makes a photograph eligible for an album. Choosing
an unapproved one is allowed -- it is how an album is built ahead of a publication -- but it
should be a choice made knowingly, not a surprise when the album goes live a photograph short.

Three things about how it is installed are worth knowing before changing it:

- `SnippetChooserViewSet` builds its widget in a `widget_class` property of its own and never
  consults `base_widget_class`, so setting that attribute looks right and does nothing.
  `test_the_widget_the_album_editor_uses_is_ours` pins it.
- `cell_template_name` is a class attribute on Wagtail's columns, not a constructor argument.
  Passing it raises `unexpected keyword argument`, hence a `Column` subclass per cell.
- The single and the multiple chooser are separate classes sharing one response method.
  Overriding only the single one left every photograph added through the tick boxes -- the way
  an album is actually filled -- drawing a broken image until the page was reloaded. A
  screenshot caught that; no service-level test would have.

Who may use any of it is in [gallery-permissions.md](gallery-permissions.md).


## Uploading into an album

The chooser has a second tab. An editor filling an album no longer has to leave the page, go
to the Field gallery, upload, come back and search for what they just uploaded — and the
workflow it is built for is thirty photographs off a phone after a site visit.

`core/choosers.py` holds it: `PhotographUploadForm` is a form over the **image**, because a
`FieldPhoto` has no file of its own — it is created by a signal when an image lands in the
Field gallery collection. The view saves the image, picks up the photograph the signal made,
writes the alt text onto it and returns it chosen, thumbnail and all, so it draws in the
album without a reload.

### One request per file

Thirty files in one request is one timeout away from losing all thirty. It gives nothing to
show progress against, and no way to retry the two that failed without re-sending the
twenty-eight that did not. So `static/core/js/field-photo-upload.js` posts them one after
another and keeps the score: a row per file, a live count, and a Retry button that re-sends
**only** the failures. A photograph that has uploaded is finished with — its id is already in
the form, so it is neither re-sent nor added to the album twice.

The endpoint answers the uploader in JSON rather than with Wagtail's HTML fragment, keyed off
an `X-Field-Photo-Upload` header. The validation is unchanged — the same form, the same
`ImageField`, the same complaint — said in a shape a script can act on. Without the header
the endpoint behaves exactly as it did, which is what the one-at-a-time chooser still gets.

The form the ids land in carries `data-multiple-choice-form`, the same attribute the Search
tab's form carries, so Wagtail's chooser modal ajaxifies it and hands the batch to the album
exactly as it does for photographs ticked off the list. Nothing reaches around the modal.

Events are delegated from the document rather than bound on load, because the modal's body
arrives by AJAX and can be replaced while it is open: there is nothing to initialise and
nothing to tear down.

### Sending a file twice does not make two

The case this guards: the server saves the photograph and the answer never arrives — a phone
losing signal between the commit and the response, which is the ordinary way thirty uploads
from a site visit go wrong. The uploader marks that file failed, the person presses Retry,
and nothing about the second request looks different from the first.

So each file carries an id, fixed when it is chosen and kept through every retry, alongside
an id for the run of the uploader it belongs to. `PhotoUploadReceipt` records what the first
request made, and a later one with the same `(uploader, session, file)` is handed that
photograph instead of making another.

Two layers, deliberately:

- the **fast path** reads the receipt before doing any work, so a retry costs a round trip;
- the **unique constraint** is what makes a duplicate impossible rather than unlikely. Two
  requests racing both try to write the receipt; the loser's transaction — image, photograph
  and all — is rolled back and it reads the winner's row. Tested by removing the fast path:
  the guarantee holds without it.

Scoped to the person and to one run. Reopening the chooser and uploading the same file again
is a new deliberate act and makes a new photograph; retrying inside one run is not. The
one-at-a-time form sends no id at all, because a person pressing Submit twice is making a
second choice with the photograph in front of them.

### The album keeps the order the photographs were chosen in

Two places lost it, and both had to be fixed.

The uploader wrote its hidden inputs as each file *finished*, so a file that failed and was
retried arrived at the end. It now rewrites the whole list in selection order every time one
completes.

And `chosen_multiple` answers `filter(pk__in=...)`, which is whatever order the table gives —
for a batch of uploads, the order they finished in. `PhotoChosenMultipleView.get_objects`
returns them in the order they were asked for instead.

Checked in a browser with the 4th and 8th uploads aborted mid-flight: the form ended up
holding `200,201,202,208,203,204,205,209,206,207` — the two retried ids in positions four and
eight, not at the end — and the album read `site-01` through `site-10`.

### Approval is one decision, placement is another

A photograph uploaded here arrives `approved_for_publication=False` **and**
`show_in_feed=False`.

The second half is the part worth writing down. The signal that creates a photograph leaves
`show_in_feed` at its default of true, and that is right where it is: the Field gallery's own
bulk upload puts photographs there *for the feed*, and approving one has always given it a
card. It is wrong for a photograph uploaded into an album, which is for that album —
approving it would otherwise also mint a standalone gallery card nobody chose. So the album's
upload form sets it, and the signal is left alone. Choosing an **existing** photograph into an
album still changes nothing about it at all; a placement is not an edit.

Three things it deliberately does not do:

- **It does not offer a collection.** A field photograph belongs in one collection: it is what
  the upload permission is checked against, what the MCP tools read, and what the signal
  watches. An image anywhere else would be an image with no photograph attached. A posted
  collection is ignored, and a test posts one.
- **It does not approve anything.** What is uploaded is unapproved, like everything else, so
  an album full of fresh uploads is still empty as far as a visitor is concerned.
- **It does not create the photograph itself.** It reads the one the signal made. A second
  route to creating photographs is how two routes drift apart.

The wording lives on the viewset, not on the form mixin: `ChooserViewSet` passes its own
labels into every view it constructs, so a label set on the mixin is overwritten on the way
in. Wagtail's default word is "Create", which is wrong here — nobody creates a photograph.

### One question about uploading, asked in one place

`core.permissions.may_upload_field_photographs` is now the only answer to "may this account
put a photograph into the Field gallery?", and the Wagtail upload button, this upload tab and
the MCP upload tools all call it.

They did not all agree before. The MCP copy was tightened in PR #54 to ask about the **Field
gallery collection** specifically — an account trusted with brand artwork is not thereby
trusted with field photographs of a customer's premises — and the admin's copy was left
asking whether the account could add an image to *some* collection. So the button in Wagtail
has been asking the weaker question since then. Writing this feature on top of the admin's
helper inherited the gap, a test caught it, and the fix was to delete the second copy rather
than add a third.
