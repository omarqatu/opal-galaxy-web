# Gallery album management (P3) — visual review

The admin workflow, captured at 1440 and 390 with `OPAL_GALLERY_ALBUMS_ENABLED=1`, from the
same throwaway database as the P2 shots: the repository's own approved field photographs from
`seed/images/`. No production data was read or written.

| Step | Files |
|---|---|
| The albums under the gallery page | `01-albums-under-the-gallery-*` |
| A new album, empty | `02-new-album-*` |
| Choosing photographs — thumbnail, category, state | `03-choosing-photographs-*` |
| Two ticked | `04-two-ticked-*` |
| Added to the album | `05-added-to-the-album-*` |
| An album with its photographs and cover | `06-album-with-photographs-*` |
| Where it appears | `07-where-it-appears-*` |
| The photographs and their state | `08-photographs-and-their-state-*` |
| The two gallery groups | `09-the-two-gallery-groups-*` |

## What changed, and why

**The chooser shows the photograph.** A snippet chooser shows an icon and a title, which is
right for a category and wrong for a photograph: an album of nine was nine identical grey
icons over nine lines of text, and "Midea 5 ton" is true of a great many photographs. Both
halves now carry the picture — the modal that lists them and the field that holds the one
chosen.

**The modal says whether a photograph is approved.** Approval is what makes one eligible for
an album. Choosing an unapproved photograph is allowed, because that is how an album is built
ahead of a publication, but it should be a choice made knowingly rather than a surprise when
the album goes live a photograph short.

**One row per photograph, not one screenful.** Wagtail stacks an inline child's fields down
the page. An album is a list, and a list of nine stacked three fields deep is a page nobody
can see the shape of.

## What these screenshots caught

Photographs added through the multi-select tick boxes — the way an album is actually filled —
came back as **broken images** until the page was reloaded. The single and the multiple
chooser are separate classes that share one method, and only the single one had been
overridden. `test_choosing_several_at_once_returns_their_thumbnails_too` is the regression.

## Mobile

The album editor: Wagtail's admin is responsive and the row layout is behind a
`min-width: 60rem` query, so at 390 each photograph stacks — thumbnail, title, cover. Usable
for a check or a quick reorder; curating a long album is still desk work.

**The chooser was not usable at all, and is the fix in this round.** Five columns in 390px is
not a narrow table: the titles wrapped a character or two to a line — "Tw / in / Inv / ert /
er / uni / ts" — the state badge was cut off past the right edge, and three photographs filled
the screen. Below 50rem each row is now laid out as a card: tick box, thumbnail, title, and
the category and state on the line under it. Six photographs fit, the titles read as titles,
and the tick boxes are 1.5rem.

The table elements are re-laid-out, not replaced. The markup, the header cells and the tick
boxes are exactly as they were, so multi-selection still works and a screen reader still reads
the cells against their headers — which replacing the table with divs would have cost.
`MobileChooserTests` holds that: the wrapper class is present, `<thead>` and
`data-multiple-choice-select` survive, and every rule inside the media query is scoped to
`.field-photo-results` so it cannot reach another chooser in the admin.
