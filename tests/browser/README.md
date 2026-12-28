# Browser regression checks

The Django suite cannot run JavaScript, so behaviour that lives only in `static/js/site.js` is
checked here in a real Chromium, using Playwright. CI does not run this yet. Adding it to CI is
planned as a separate PR.

## `homepage_dialogs.js`

Covers the home page's brand video dialog, the photo viewer (lightbox) and the footer's folding
link groups. It was written for the bug where opening a gallery photo also opened the video
player: `site.js` declared `show` (and `phone`) twice in one function scope, so the gallery
called the video's function.

What it checks:

- **The report's steps:** open and close the video, then open and close a gallery photo. This runs
  in English and Arabic, on desktop and on a phone, and closes each dialog with its close button,
  with Escape and by clicking the backdrop. The phone player fills the whole screen, so it has no
  backdrop to click.
- **Gallery before video:** the photo viewer is used first, including the next and previous
  buttons, the arrow keys (direction depends on RTL) and swiping on a phone. The video is then
  checked to still work normally.
- **Repeated use:** three rounds of video, then gallery. The video is opened with a click and
  with the Space key.
- **During every gallery interaction:**
  - no request is made for the video files or their caption files;
  - no `brand_video_*` analytics event is sent;
  - the player has no source and is not playing;
  - the photo shown has actually loaded: the image is complete, `naturalWidth` is above 0 and
    the response was 200.
- **On every close:**
  - only the intended dialog was open;
  - focus returns to the element that opened the dialog;
  - the scroll position is kept, or restored after the video.
- **Footer resizing and rotation** on `/`, `/ar/` and, as a control, `/about/`: the groups are
  open with `tabindex="-1"` above 640 px and folded at 640 px or below, whatever the orientation.
  On the home page it also checks that the video badge still follows portrait and landscape.

Analytics events are recorded by a `window.gtag` stub that the script injects into the page.
Google's tag is never loaded.

## Running it

You need PostgreSQL 17 as described in `CLAUDE.md`, plus Playwright with Chromium. Then run:

```bash
export DEBUG=1 DATA_DIR=/tmp/data DATABASE_URL=postgres://opal:opal@localhost:5432/opal
python manage.py migrate
python manage.py seed_site
python manage.py shell < tests/browser/fixture.py     # brand video on, four home-page photos
python manage.py runserver 127.0.0.1:8000 &
node tests/browser/homepage_dialogs.js
```

`fixture.py` runs only with `DEBUG` on and only once per database. It publishes a home-page
revision and adds photographs, so it is for local test databases only.

The script prints PASS or FAIL for each scenario, then each failed check with its details. It
exits with 1 if anything failed. Set `OPAL_BASE_URL` to point it at another local server.
