# Browser regression checks

The Django suite cannot run JavaScript, so behaviour that lives only in `static/js/site.js` is
checked here in a real Chromium, using Playwright. CI does not run this yet. Adding it to CI is
tracked separately in omarqatu/opal-galaxy-web#71.

| File | What it is |
|---|---|
| `homepage_dialogs.js` | The run. It prints PASS, FAIL or SKIP for each scenario and exits with 1 if any check fails. |
| `instrument.js` | In-page recorder, installed before the site's scripts (described below). |
| `playback.js` | Decides whether the brand video started, and whether a failure to start is a FAIL or an allowed SKIP. |
| `playback.test.js` | Regression tests for `playback.js`. They need Chromium but no site and no database. |
| `fixture.py` | Local test content: the brand video switched on and four home-page photos. |
| `.gitignore` | Keeps real video files out of Git. |

## What it checks

These are the home page's brand video dialog, the photo viewer (lightbox) and the footer's folding
link groups. The run is split into groups. Choose them with `OPAL_BROWSER_ONLY`, for example
`OPAL_BROWSER_ONLY=timing,keyboard`.

| Group | Scenarios |
|---|---|
| `report` | Open and close the video, then open and close a photo. Runs in EN and AR, on desktop and on a phone, closing with the close button, Escape or the backdrop. The phone player fills the whole screen, so there is no backdrop to click there. |
| `gallery-first` | The photo viewer before any video. It uses next and previous, the arrow keys (their direction follows RTL) and a swipe on the phone. Then the video is checked to still work. |
| `repeated` | Three rounds of video, then gallery. The video is opened with a click and with Space. |
| `timing` | A photo opened 0, 50, 100, 250, 500 or 1000 ms after the video closes. The video is closed with the close button, Escape or the backdrop. Navigation is a real mouse wheel and a click at the photo's coordinates. Checks:<br>• the video closing makes no scroll call after the next interaction has begun;<br>• the page behind the viewer does not move;<br>• the position is kept and focus returns to the photo. |
| `keyboard` | Tab to a photo, then press Enter once the focus scroll has finished. Same checks as `timing`. |
| `milestones` | Needs real, playable video files. It plays the video at 4× speed and checks that `brand_video_play`, `_25`, `_50`, `_75`, `_complete` and `_close` are each sent once and in order. Each event must carry the right variant, duration, language and path. When playback does not start, see *When playback may be skipped* below. |
| `footer` | Resizing and rotating on `/`, `/ar/` and `/about/` (the control page, which has no video). The groups are open with `tabindex="-1"` above 640 px and folded at 640 px or below. It also checks that the video's duration badge follows the orientation, where the page shows one. |

Every gallery interaction also checks four things:

- no request is made for the video or caption files;
- no `brand_video_*` analytics event is sent;
- the photo actually loads: it is complete, `naturalWidth` is above 0 and the server answered 200;
- only the intended dialog is open.

## How it measures

The rules below came out of investigating why a production check once saw the page jump back to
the video section while the photo viewer was open.

1. **Record, don't sample.** `instrument.js` records three things:
   - **calls that move or focus the page:** every `scrollTo`, `scrollBy`, `scroll`, `scrollIntoView`, `focus()` (with its options) and dialog `showModal`/`close`. Each comes with a timestamp, the scroll position and the line of `site.js` that made the call. Production's hashed names such as `site.<hash>.js` are recognised;
   - **frame samples:** the scroll position at every animation frame where it changed;
   - **analytics:** what the site hands to `gtag`.

   A check that the page did not move uses these frame samples. A check that the site did not scroll looks for scroll calls attributed to `site.js`.
2. **No scrolling actions while a dialog is open.** Several Playwright actions scroll their target into view first: `scrollIntoViewIfNeeded()`, `click()`, `hover()`, `click({ trial: true })` and `locator.screenshot()`. Aimed at the video section while the viewer is open, they move the page behind it. `boundingBox()`, `isVisible()` and `evaluate()` only read. `outsideDialogs()` stops the run if a scrolling action is attempted while a dialog is open.
3. **Wait for conditions, not for time.** The run waits for one of these:
   - a dialog to reach the expected state;
   - a photo to finish loading;
   - the scroll position to stay unchanged for several frames (`__scrollIdle`).

   The only deliberate wait is the delay under test in `timing`.
4. **Let input land.** Chromium applies a wheel scroll asynchronously. Each wheel step waits until the position has changed and is still again. Otherwise a click can land on the wrong element, or a late scroll can move the page behind a dialog that has just opened. Keyboard focus moves are smooth too (`scroll-behavior: smooth`), so Enter waits for the focus scroll to finish. A person cannot press Enter on a link they have not seen yet.

### About the original observation

A production check recorded the photo opening at `scrollY` 5824, then 480 while the viewer was still
open, then 480 after closing it. We have not been able to reproduce this from the site's own code.

- **Tests that found no site cause:** 106 local runs and 16 on production. They covered EN and AR, desktop and mobile, delays of 0 to 1000 ms, and wheel, locator, keyboard and scripted navigation. In none of them did `site.js` make a scroll call after the next interaction began.
- **The video close sequence:** it finishes within about 12 ms of the click.
- **Measurement calls on production:** with the viewer open, `locator.scrollIntoViewIfNeeded()` or `locator.screenshot()` aimed at the video poster moves the page from about 5280 to 549 and leaves the viewer open. That matches the recorded sequence.

This is a **plausible explanation, not a proven cause**: the script used for that check has not been
seen. The `timing` and `keyboard` groups now check the expected behaviour itself, so a real
regression of this kind would fail them.

### When playback may be skipped

`milestones` needs a video that really plays. Only one case reports SKIP: a **local** run (`127.0.0.1`,
`localhost` or `[::1]`) where the file the player loaded is one of `fixture.py`'s stand-ins. The
check is by file name: stand-ins are uploaded as `opal-browser-placeholder-landscape.mp4` and
`…-portrait.mp4` (`PLACEHOLDER_PREFIX` in both files), and a real file given to the fixture may not be
named like one.

Everything else is a **FAIL**, with the reason:

- a real video that errors: a media error, or no `<source>` could be loaded;
- a real video that does not start within 8 s;
- any video at all on a remote run, production included, even one that happens to carry the placeholder name.

A timeout or an error code alone never leads to a SKIP. An unexpected exception (from Playwright, a
page that closed, a missing player) is not caught: it fails the scenario as `scenario ran to the end`.

Run the regression tests for these rules with:

```bash
node --test tests/browser/playback.test.js
```

## Known gap: Safari on iPhone

Only Chromium is available where this run was developed. Two things are untested in WebKit:

- **The video close:** `window.scrollTo(0, pageY)` in the video close handler inherits `scroll-behavior: smooth`. In Chromium it never moves the page, because `html.vmodal-open { overflow: hidden }` keeps the page still while the video is open. Safari on iOS has historically let the page scroll behind `overflow: hidden` on touch devices. If it does here, closing the video would *animate* back to the saved position, and that animation could overlap whatever the visitor does next.
- **The photo viewer:** it has no scroll lock. In Chromium, wheel or touch input that is still in flight when a photo opens finishes behind the viewer. That is the browser completing the visitor's own scroll, not the site moving the page, but it has not been checked on iOS.

To check by hand on a real iPhone, in Safari, on `/` and `/ar/`:

1. Play the video, then try to scroll the page behind it.
2. Close the video and immediately scroll to the gallery and open a photo.
3. Note whether the page moves while the photo is open, and where it is after closing the photo.

If it moves, record a screen capture and the iOS version before changing any code.

## Running it locally

You need PostgreSQL 17 as described in `CLAUDE.md`, plus Playwright with Chromium. Then run:

```bash
export DEBUG=1 DATA_DIR=/tmp/data DATABASE_URL=postgres://opal:opal@localhost:5432/opal
python manage.py migrate
python manage.py seed_site
python manage.py shell < tests/browser/fixture.py     # brand video on, four home-page photos
python manage.py runserver 127.0.0.1:8000 &
node tests/browser/homepage_dialogs.js
```

`fixture.py` runs only with `DEBUG` on, and only once per database. It publishes a home-page
revision and adds photographs, so it is for local test databases only.

### Real video files (optional)

By default `fixture.py` uploads tiny stand-in files named `opal-browser-placeholder-*.mp4`. They
are enough for the request checks but do not play, so on a local run `milestones` reports SKIP.
To check playback, make two short files **outside the
repository** and point the fixture at them:

```bash
mkdir -p /tmp/opal-video
ffmpeg -f lavfi -i testsrc=size=1280x720:rate=25 -t 8 -c:v libx264 -pix_fmt yuv420p -movflags +faststart /tmp/opal-video/landscape.mp4
ffmpeg -f lavfi -i testsrc=size=720x1280:rate=25 -t 8 -c:v libx264 -pix_fmt yuv420p -movflags +faststart /tmp/opal-video/portrait.mp4
OPAL_BROWSER_VIDEO_LANDSCAPE=/tmp/opal-video/landscape.mp4 \
OPAL_BROWSER_VIDEO_PORTRAIT=/tmp/opal-video/portrait.mp4 \
python manage.py shell < tests/browser/fixture.py
```

The fixture refuses a path inside the repository, and `tests/browser/.gitignore` ignores video
files, so a real file cannot be committed by accident.

## Running it against production (opt-in, read-only)

```bash
OPAL_BASE_URL=https://opalgalaxy.ae OPAL_BROWSER_ALLOW_REMOTE=1 node tests/browser/homepage_dialogs.js
```

- **Opt-in:** without `OPAL_BROWSER_ALLOW_REMOTE=1`, any address other than `127.0.0.1`, `localhost` or `[::1]` is refused before a browser starts.
- **Read-only:** every request other than GET or HEAD is aborted in the browser. Service workers are blocked. No form is ever submitted.
- **No analytics pollution:** these are aborted on every run, local or remote:
  - Google's tag and collection hosts (`googletagmanager.com`, `google-analytics.com`, `analytics.google.com`, `doubleclick.net`);
  - the site's `analytics.js`, hashed or not;
  - Cloudflare's beacon (`cloudflareinsights.com`);
  - the site's own click log (`/api/click-log/`).

  The `gtag` stub records events locally instead. The run fails if any such request completes (`run: no analytics or write request left the browser`). The run also fails if the stub was ever replaced by a real tag.
- **Lighter by default:** remote runs use `report` (close button only), `timing` (0 and 1000 ms), `keyboard`, `milestones` (desktop only) and `footer`. Each video open downloads part of the real file from the site, so keep remote runs occasional.
- **Still visible to the server:** the site's server and Cloudflare's own request logs still see the page and file requests. They are ordinary visits; only analytics is suppressed.
- **No fixture is needed:** the run reads whatever the live site shows. A check that the live page cannot support reports SKIP with the reason, but never video playback: a video that does not play on a remote site is a FAIL. For example, production prints no duration badge, so the badge check is skipped there.
