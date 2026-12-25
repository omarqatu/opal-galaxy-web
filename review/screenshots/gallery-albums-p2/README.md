# Gallery albums (P2) — visual review

Captured from a throwaway database with `OPAL_GALLERY_ALBUMS_ENABLED=1`, at
`deviceScaleFactor: 2`. No production content was used: the photographs are generated
placeholders, so judge the layout, the typography, the RTL mirroring and the chrome — not the
pictures.

The fixture: four published albums (9, 6, 4 and 5 photographs), one of them with an **Arabic-only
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

Widths are 1440, 768 and 390; languages are `en` and `ar`.

## What these caught

- A multi-line `{# … #}` comment rendering as visible text on the empty-album page. Django's
  `{# #}` is single-line only; it is now `{% comment %}`, and a test asserts no template syntax
  reaches the page.
- "Albums", "Photos" and the photograph count untranslated on the Arabic pages, with the count
  reading "photographs 9" in RTL. Arabic strings added, with all six plural forms.
- A featured album card running most of a phone screen tall, because it inherited the
  photograph treatment of showing the source at its own proportions. A cover only stands for
  what is inside, so featured album cards are a 4:3 crop.
- "0 photographs" on the empty-album page.


The home-page shots are of the `#projects` section itself rather than the whole page, so the site's fixed header sits over the top of them. That is the capture, not the page.
