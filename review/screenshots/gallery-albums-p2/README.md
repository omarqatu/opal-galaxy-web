# Gallery albums (P2) — visual review

Captured with `OPAL_GALLERY_ALBUMS_ENABLED=1` at `deviceScaleFactor: 2` and saved at 1.5x (sharp on a retina screen, two thirds of the pixels), from a throwaway
database built out of **the repository's own approved field photographs** — `seed/images/gal-*.jpg`
with the bilingual alt text and captions from `seed/opal.json`, the same eight photographs the
site already ships. No production data was read or written.

The fixture: four published albums (9, 6, 4 and 3 photographs), one with an **Arabic-only
title**; five standalone photographs; three categories; and one album whose every photograph has
been withdrawn, for the empty state.

| View | File |
|---|---|
| Home page, gallery section — mixed cards | `home-{en,ar}-{1440,768,390}.jpg` |
| Gallery, All | `gallery-all-…` |
| Gallery, Albums only | `gallery-albums-…` |
| Gallery, Photos only | `gallery-photos-…` |
| Album detail | `album-…` |
| Album with every photograph withdrawn | `album-empty-…` |
| The shared viewer, opened from an album | `viewer-…` |

Widths 1440, 768 and 390; languages `en` and `ar`. The home-page shots are of the `#projects`
section itself rather than the whole page, so the site's fixed header sits over the top of
them — that is the capture, not the page.

## Against the approved UX

| | |
|---|---|
| **Prominent album covers** | The cover fills the card; the only thing over it is the count badge |
| **Clear titles and counts** | Title under the card, then "9 photographs · Projects"; the badge repeats the count on the cover |
| **Balanced card proportions** | Every album card is a 3:4 crop — the gallery's own proportion — so a featured album stands exactly as tall as the featured photograph beside it |
| **Albums vs standalone photographs** | A badge, a count line, and the card links to a page instead of opening the viewer. A photograph is shown at its own proportions; a cover is cropped |
| **Mobile-first** | One column at 390 with full-width cards; both filter rows scroll sideways rather than wrapping into a wall of pills |

## What earlier rounds of these caught

- A multi-line `{# … #}` comment rendering as visible text — **twice**, once on the album page
  and once on the gallery filters. Django's `{# #}` is single-line only. Both are
  `{% comment %}` now, and `TemplateCommentTests` scans every template so there is no third time.
- "Albums", "Photos" and the photograph count untranslated on the Arabic pages, the count
  reading "photographs 9" in RTL. Arabic strings added with all six plural forms.
- A featured album card running most of a phone screen tall, then — once that was capped at
  4:3 — standing conspicuously shorter than the featured photograph beside it. 3:4 for both.
- "0 photographs" on the empty-album page.
