/*
 * Browser regression run for the home page's two dialogs (brand video, photo viewer) and the
 * footer's folding link groups. Not part of the Django suite: it drives a real Chromium against a
 * running site. See tests/browser/README.md for how to start one and what each group covers.
 *
 *   node tests/browser/homepage_dialogs.js                      # local site, every group
 *   OPAL_BROWSER_ONLY=timing,keyboard node tests/browser/homepage_dialogs.js
 *   OPAL_BASE_URL=https://opalgalaxy.ae OPAL_BROWSER_ALLOW_REMOTE=1 node tests/browser/homepage_dialogs.js
 *
 * Prints PASS / FAIL / SKIP per scenario and the failed checks; exits 1 if any check fails.
 *
 * Measuring rules this file keeps (see README.md, "How it measures"):
 *  - While a dialog is open, nothing outside it is touched with a Playwright action that scrolls
 *    (scrollIntoViewIfNeeded, click, hover, screenshot of a page element): reads only, through
 *    boundingBox() or evaluate(). outsideDialogs() enforces it.
 *  - No fixed sleeps to "let things settle": the run waits for a condition (a dialog state, a
 *    loaded photo) or for the scroll position to stay still for a number of frames. The one
 *    deliberate wait is the delay under test in the timing group.
 *  - Movement is judged from frame-by-frame scroll samples and from the recorded calls that can
 *    scroll, attributed to the site's own script, not from two readings of scrollY.
 */
'use strict';
const { chromium, devices } = require('playwright');
const { instrument, ANALYTICS } = require('./instrument');
const { waitForPlaybackStart, decidePlayback } = require('./playback');

const BASE = (process.env.OPAL_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const LOCAL = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$/.test(BASE);
if (!LOCAL && process.env.OPAL_BROWSER_ALLOW_REMOTE !== '1') {
  console.error(`Refusing to run against ${BASE}: a site other than a local one needs OPAL_BROWSER_ALLOW_REMOTE=1.\n`
    + 'Remote runs are read-only: every request other than GET/HEAD is blocked, and so is all analytics.');
  process.exit(2);
}
const ALL_GROUPS = ['report', 'gallery-first', 'repeated', 'timing', 'keyboard', 'milestones', 'footer'];
// A remote run is kept light: every opened video downloads part of the real file from the site.
const REMOTE_GROUPS = ['report', 'timing', 'keyboard', 'milestones', 'footer'];
const GROUPS = (process.env.OPAL_BROWSER_ONLY ? process.env.OPAL_BROWSER_ONLY.split(',') : (LOCAL ? ALL_GROUPS : REMOTE_GROUPS))
  .map((g) => g.trim()).filter(Boolean);
GROUPS.forEach((g) => { if (!ALL_GROUPS.includes(g)) { console.error(`Unknown group "${g}". Groups: ${ALL_GROUPS.join(', ')}`); process.exit(2); } });
const DELAYS = LOCAL ? [0, 50, 100, 250, 500, 1000] : [0, 1000];

const DESKTOP = { viewport: { width: 1366, height: 800 } };
const MOBILE = devices['Pixel 5'];
const results = [];
const guard = { blocked: 0, leaked: [] };

function check(scenario, name, pass, detail) {
  results.push({ scenario, name, status: pass ? 'pass' : 'fail', detail: detail || '' });
}
function skip(scenario, name, detail) {
  results.push({ scenario, name, status: 'skip', detail: detail || '' });
}

// ------------------------------------------------------------------ page harness
async function newContext(browser, contextOptions) {
  const context = await browser.newContext({ ...contextOptions, serviceWorkers: 'block' });
  // Routing also turns off the HTTP cache, so a second play still shows up as a request.
  await context.route('**/*', (route) => {
    const request = route.request();
    const readOnly = request.method() === 'GET' || request.method() === 'HEAD';
    if (ANALYTICS.test(request.url()) || (!LOCAL && !readOnly)) { guard.blocked++; return route.abort(); }
    return route.continue();
  });
  context.on('requestfinished', (request) => {
    const readOnly = request.method() === 'GET' || request.method() === 'HEAD';
    if (ANALYTICS.test(request.url()) || (!LOCAL && !readOnly)) guard.leaked.push(request.method() + ' ' + request.url());
  });
  return context;
}

async function openPage(browser, contextOptions, path) {
  const context = await newContext(browser, contextOptions);
  const page = await context.newPage();
  const errors = [];
  const requests = [];
  const responses = new Map();
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => requests.push(r.url()));
  page.on('response', (r) => responses.set(r.url(), r.status()));
  await page.addInitScript(instrument);
  await page.goto(BASE + path);
  const video = await page.evaluate(() => {
    const data = document.getElementById('brand-video-data');
    if (!data) return { urls: [], cfg: null };
    const cfg = JSON.parse(data.textContent) || {};
    const urls = [];
    [cfg.landscape, cfg.portrait].forEach((v) => {
      if (!v) return;
      urls.push(new URL(v.src, location.href).href);
      (v.tracks || []).forEach((t) => urls.push(new URL(t.src, location.href).href));
    });
    return { urls, cfg };
  });
  const videoRequestsSince = (mark) => requests.slice(mark).filter((u) => video.urls.some((v) => u.startsWith(v)));
  return {
    page, context, errors, responses, video,
    mark: () => requests.length,
    videoRequestsSince,
    waitForVideoRequest: (mark, ms) => until(() => videoRequestsSince(mark).length > 0, ms),
    events: () => page.evaluate(() => window.__events.map((e) => e.name)),
  };
}

// Polls a condition held in this process (requests seen so far) until it holds or time runs out.
async function until(condition, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (condition()) return true; await new Promise((r) => setTimeout(r, 25)); }
  return condition();
}

const now = (page) => page.evaluate(() => window.__now());
const scrollIdle = (page, frames = 12, timeout = 6000) =>
  page.evaluate(([f, t]) => window.__scrollIdle(f, t), [frames, timeout]);
const dialogOpen = (page, id, open) =>
  page.waitForFunction(([i, o]) => document.getElementById(i).open === o, [id, open], { timeout: 5000 })
    .catch(async () => {
      const state = await page.evaluate(() => ({ y: Math.round(scrollY), focus: document.activeElement && document.activeElement.className,
        open: Array.from(document.querySelectorAll('dialog[open]')).map((d) => d.id) }));
      throw new Error(`waited 5s for #${id} to be ${open ? 'open' : 'closed'}; page: ${JSON.stringify(state)}`);
    });

// The scroll positions seen frame by frame in (t0, t1], with the position at t0 as the baseline.
function movement(page, t0, t1) {
  return page.evaluate(([a, b]) => {
    const s = window.__samples;
    const base = s.filter((x) => x.t <= a).pop() || { y: Math.round(scrollY) };
    const inside = s.filter((x) => x.t > a && (b === null || x.t <= b));
    const ys = [base.y].concat(inside.map((x) => x.y));
    return { from: base.y, min: Math.min.apply(null, ys), max: Math.max.apply(null, ys), path: inside.map((x) => x.t + 'ms:' + x.y).join(' ') };
  }, [t0, t1]);
}
const still = (m) => m.max - m.min <= 1;

// Calls made by the site's own script since t that can move the page: any scroll call, and any
// focus() not marked preventScroll.
function siteScrollsSince(page, t) {
  return page.evaluate((since) => window.__calls
    .filter((c) => c.t >= since && c.from && (c.kind === 'scroll' || (c.kind === 'focus' && !c.preventScroll)))
    .map((c) => `${c.t}ms ${c.kind} ${c.target} ${c.args} @${c.from.replace(/.*site\.js/, 'site.js')}`), t);
}

// Methodology guard: Playwright actions on page elements scroll them into view first. Behind an
// open dialog that moves the page, which is exactly what these checks are meant to catch.
async function outsideDialogs(page, what) {
  const open = await page.evaluate(() => Array.from(document.querySelectorAll('dialog[open]')).map((d) => d.id));
  if (open.length) throw new Error(`methodology: "${what}" would scroll the page behind the open dialog(s) ${open.join(', ')}; read positions with boundingBox()/evaluate() instead`);
}

async function snapshot(page) {
  return page.evaluate(() => {
    const links = Array.from(document.querySelectorAll('[data-lightbox]'));
    const player = document.querySelector('[data-video-player]');
    const active = document.activeElement;
    return {
      y: Math.round(window.scrollY),
      videoOpen: document.getElementById('brand-video-dialog').open,
      lightboxOpen: document.getElementById('lightbox').open,
      lockClass: document.documentElement.classList.contains('vmodal-open'),
      playerSources: player ? player.querySelectorAll('source').length : 0,
      playerPaused: player ? player.paused : true,
      focusIsPoster: active === document.querySelector('[data-video-open]'),
      focusInVideo: document.getElementById('brand-video-dialog').contains(active),
      focusInLightbox: document.getElementById('lightbox').contains(active),
      focusLinkIndex: links.indexOf(active),
      stubInPlace: !!(window.gtag && window.gtag.__stub),
    };
  });
}

// A point on the dialog's backdrop: the element there is the dialog itself, not its content.
async function backdropPoint(page, selector) {
  return page.evaluate((sel) => {
    const dialog = document.querySelector(sel);
    const w = innerWidth, h = innerHeight;
    const candidates = [[w / 2, h - 2], [w / 2, 2], [2, h / 2], [w - 2, h / 2], [2, h - 2], [w - 2, h - 2]];
    for (const [x, y] of candidates) if (document.elementFromPoint(x, y) === dialog) return { x, y };
    return null;
  }, selector);
}

// Closes a dialog by button, Escape or backdrop, and waits until it is closed. Buttons inside the
// dialog are fixed-position, so clicking them does not scroll the page.
async function pressClose(page, which, how) {
  const selector = which === 'video' ? '#brand-video-dialog' : '#lightbox';
  if (how === 'escape') await page.keyboard.press('Escape');
  else if (how === 'button') await page.click(which === 'video' ? '[data-video-close]' : '.lightbox__close');
  else {
    const point = await backdropPoint(page, selector);
    if (!point) return false;
    await page.mouse.click(point.x, point.y);
  }
  await dialogOpen(page, selector.slice(1), false);
  return true;
}

async function scrollToGallery(page) {
  await outsideDialogs(page, 'scroll to the gallery');
  await page.evaluate(() => {
    const gallery = document.getElementById('gallery');
    window.scrollTo({ top: gallery.getBoundingClientRect().top + window.scrollY - 120, behavior: 'instant' });
  });
  await scrollIdle(page);
}

async function waitForPhoto(page, expectedHref) {
  try {
    await page.waitForFunction((href) => {
      const img = document.querySelector('#lightbox img');
      return img && img.src === href && img.complete && img.naturalWidth > 0;
    }, expectedHref, { timeout: 5000 });
    return true;
  } catch (e) {
    return false;
  }
}

const photoHrefs = (page) => page.evaluate(() => Array.from(document.querySelectorAll('[data-lightbox]')).map((a) => a.href));

// ------------------------------------------------------------------ the pieces
async function videoOpenClose(h, label, how, opener) {
  const { page } = h;
  await outsideDialogs(page, 'bring the video poster into view');
  await page.locator('[data-video-open]').scrollIntoViewIfNeeded();
  await scrollIdle(page);
  const before = await snapshot(page);
  const mark = h.mark();
  const eventsBefore = (await h.events()).length;
  if (opener === 'space') { await page.focus('[data-video-open]'); await page.keyboard.press(' '); }
  else await page.click('[data-video-open]');
  await dialogOpen(page, 'brand-video-dialog', true);
  const open = await snapshot(page);
  check(label, 'video: only the video dialog is open', open.videoOpen && !open.lightboxOpen);
  check(label, 'video: focus is inside the video dialog', open.focusInVideo);
  check(label, 'video: page scroll is locked', open.lockClass);
  check(label, 'video: the file is requested on play', await h.waitForVideoRequest(mark, 3000));
  const opened = (await h.events()).slice(eventsBefore);
  check(label, 'video: brand_video_play sent once', opened.filter((n) => n === 'brand_video_play').length === 1,
        JSON.stringify(opened));
  const closed = await pressClose(page, 'video', how);
  if (!closed) { check(label, `video: close via ${how}`, false, 'no backdrop reachable'); return; }
  await scrollIdle(page);
  const after = await snapshot(page);
  check(label, `video: closed via ${how}`, !after.videoOpen && !after.lightboxOpen);
  check(label, 'video: focus back on the poster', after.focusIsPoster);
  check(label, 'video: scroll position restored', Math.abs(after.y - before.y) <= 2, `${before.y} -> ${after.y}`);
  check(label, 'video: source removed, nothing playing', after.playerSources === 0 && after.playerPaused);
  check(label, 'video: scroll lock released', !after.lockClass);
  const all = (await h.events()).slice(eventsBefore);
  check(label, 'video: brand_video_close sent once', all.filter((n) => n === 'brand_video_close').length === 1);
}

// Opens photo `index`, optionally steps through it, closes it, and checks the video was never
// involved and the page behind never moved.
async function galleryOpenClose(h, label, how, index, steps) {
  const { page } = h;
  await scrollToGallery(page);
  const links = page.locator('[data-lightbox]');
  const count = await links.count();
  await outsideDialogs(page, 'bring the photo into view');
  await links.nth(index).scrollIntoViewIfNeeded();   // what click() would do, done before measuring
  await scrollIdle(page);
  const before = await snapshot(page);
  const mark = h.mark();
  const eventsBefore = (await h.events()).length;
  const t0 = await now(page);
  await outsideDialogs(page, 'click the photo');
  await links.nth(index).click();
  await dialogOpen(page, 'lightbox', true);

  const hrefs = await photoHrefs(page);
  const open = await snapshot(page);
  check(label, 'gallery: only the photo viewer is open', open.lightboxOpen && !open.videoOpen);
  check(label, 'gallery: focus is inside the photo viewer', open.focusInLightbox);
  check(label, 'gallery: the clicked photo loads (naturalWidth > 0)', await waitForPhoto(page, hrefs[index]));
  check(label, 'gallery: the photo responds 200', h.responses.get(hrefs[index]) === 200,
        String(h.responses.get(hrefs[index])));

  let at = index;
  for (const step of steps || []) {
    if (step.kind === 'button') await page.click(step.dir > 0 ? '.lightbox__next' : '.lightbox__prev');
    else if (step.kind === 'key') await page.keyboard.press(step.key);
    else if (step.kind === 'swipe') {
      await page.evaluate((dx) => {
        const box = document.getElementById('lightbox');
        const touch = (x) => new Touch({ identifier: 1, target: box, clientX: x, clientY: 300 });
        box.dispatchEvent(new TouchEvent('touchstart', { touches: [touch(200)], changedTouches: [touch(200)], bubbles: true }));
        box.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [touch(200 + dx)], bubbles: true }));
      }, step.dx);
    }
    at = (at + step.expect + count) % count;
    check(label, `gallery: ${step.name} shows photo ${at + 1} and it loads`, await waitForPhoto(page, hrefs[at]));
    const now_ = await snapshot(page);
    check(label, `gallery: ${step.name} keeps only the viewer open`, now_.lightboxOpen && !now_.videoOpen);
  }

  await scrollIdle(page, 20);                       // watch the page behind for a moment
  const tClose = await now(page);
  const whileOpen = await movement(page, t0, tClose);
  check(label, 'gallery: the page behind did not move while the viewer was open', still(whileOpen),
        `${whileOpen.min}..${whileOpen.max} ${whileOpen.path}`);
  await pressClose(page, 'lightbox', how);
  await scrollIdle(page);
  const after = await snapshot(page);
  check(label, `gallery: closed via ${how}, no dialog left open`, !after.lightboxOpen && !after.videoOpen);
  check(label, 'gallery: focus back on the clicked photo', after.focusLinkIndex === index, String(after.focusLinkIndex));
  check(label, 'gallery: scroll position kept', Math.abs(after.y - before.y) <= 2, `${before.y} -> ${after.y}`);
  const scrolls = await siteScrollsSince(page, t0);
  check(label, 'gallery: the site made no call that scrolls the page', scrolls.length === 0, scrolls.join(' | '));
  check(label, 'gallery: no video request', h.videoRequestsSince(mark).length === 0, h.videoRequestsSince(mark).join(' '));
  const sent = (await h.events()).slice(eventsBefore).filter((n) => n.indexOf('brand_video_') === 0);
  check(label, 'gallery: no brand_video_* analytics event', sent.length === 0, JSON.stringify(sent));
  check(label, 'gallery: video player untouched', after.playerSources === 0 && after.playerPaused && !after.lockClass);
}

// The follow-up question: a photo opened soon after the video closes. Navigation is a real mouse
// wheel and a click at the photo's coordinates, so Playwright itself never scrolls anything.
async function closeThenGallery(h, label, delay, videoClose) {
  const { page } = h;
  await outsideDialogs(page, 'bring the video poster into view');
  await page.locator('[data-video-open]').scrollIntoViewIfNeeded();
  await scrollIdle(page);
  await page.click('[data-video-open]');
  await dialogOpen(page, 'brand-video-dialog', true);
  const closed = await pressClose(page, 'video', videoClose);
  if (!closed) { check(label, `timing: close video via ${videoClose}`, false, 'no backdrop reachable'); return; }
  if (delay) await page.waitForTimeout(delay);      // the delay under test, not a settle

  const tNav = await now(page);
  const eventsBefore = (await h.events()).length;
  const mark = h.mark();
  const link = page.locator('[data-lightbox]').nth(1);
  const viewport = page.viewportSize();
  await page.mouse.move(viewport.width / 2, viewport.height / 2);
  for (let i = 0; i < 120; i++) {
    const offset = await link.evaluate((a) => { const r = a.getBoundingClientRect(); return (r.top + Math.min(r.bottom, r.top + 400)) / 2 - innerHeight / 2; });
    if (Math.abs(offset) < innerHeightThird(viewport)) break;
    await wheelAndLand(page, Math.sign(offset) * Math.min(Math.abs(offset), 240));
  }
  const box = await link.boundingBox();
  const target = await page.evaluate(([x, y]) => { const el = document.elementFromPoint(x, y); return el && el.closest('[data-lightbox]') ? 'photo' : (el ? el.tagName + '.' + el.className : 'nothing'); },
    [box.x + box.width / 2, box.y + Math.min(box.height / 2, 200)]);
  if (target !== 'photo') throw new Error(`the wheel did not bring the photo under the pointer (found ${target}, photo top ${Math.round(box.y)})`);
  const yAtClick = await page.evaluate(() => Math.round(scrollY));
  const tClick = await now(page);
  await page.mouse.click(box.x + box.width / 2, box.y + Math.min(box.height / 2, 200));
  await dialogOpen(page, 'lightbox', true);
  const hrefs = await photoHrefs(page);
  check(label, 'timing: the photo opens and loads', await waitForPhoto(page, hrefs[1]));
  await scrollIdle(page, 30);                       // watch the page behind for half a second
  const tClose = await now(page);
  const whileOpen = await movement(page, tClick, tClose);
  check(label, 'timing: the page behind did not move while the viewer was open', still(whileOpen),
        `${whileOpen.min}..${whileOpen.max} ${whileOpen.path}`);
  const mid = await snapshot(page);
  check(label, 'timing: the video did not reopen', !mid.videoOpen && mid.lightboxOpen);
  await pressClose(page, 'lightbox', 'escape');
  await scrollIdle(page);
  const after = await snapshot(page);
  check(label, 'timing: position kept after closing the viewer', Math.abs(after.y - yAtClick) <= 2, `${yAtClick} -> ${after.y}`);
  check(label, 'timing: focus back on the clicked photo', after.focusLinkIndex === 1, String(after.focusLinkIndex));
  const scrolls = await siteScrollsSince(page, tNav);
  check(label, 'timing: the video close did not scroll after the next interaction began', scrolls.length === 0, scrolls.join(' | '));
  check(label, 'timing: no video request after navigation', h.videoRequestsSince(mark).length === 0);
  const sent = (await h.events()).slice(eventsBefore).filter((n) => n === 'brand_video_play');
  check(label, 'timing: no brand_video_play after navigation', sent.length === 0);
}
const innerHeightThird = (viewport) => viewport.height / 6;

// Chromium applies a wheel scroll asynchronously. Reading the position straight after
// mouse.wheel() can see the page before the scroll lands; a click based on that reading then hits
// the wrong place, or the late scroll moves the page behind a dialog that has just opened. So each
// step waits until the position has changed (or the page could not move) and is still again.
async function wheelAndLand(page, dy) {
  const y0 = await page.evaluate(() => Math.round(scrollY));
  await page.mouse.wheel(0, dy);
  await page.waitForFunction((start) => Math.round(scrollY) !== start, y0, { timeout: 1500 }).catch(() => {});
  await scrollIdle(page, 3, 2000);
}

// Keyboard: Tab to a photo, wait until the page has finished scrolling to it (scroll-behavior is
// smooth, so the focus scroll animates), then Enter. Pressing Enter before that would open the
// viewer while the browser is still bringing the link into view: a test artefact, not the site.
async function keyboardToPhoto(h, label) {
  const { page } = h;
  const index = 1;
  let reached = false;
  for (let i = 0; i < 400 && !reached; i++) {
    await page.keyboard.press('Tab');
    reached = await page.evaluate((n) => document.activeElement === document.querySelectorAll('[data-lightbox]')[n], index);
  }
  check(label, 'keyboard: Tab reaches the photo', reached);
  if (!reached) return;
  const settled = await scrollIdle(page, 12, 8000);
  check(label, 'keyboard: the focus scroll finishes before Enter', settled.idle);
  const yBefore = settled.y;
  const t0 = await now(page);
  await page.keyboard.press('Enter');
  await dialogOpen(page, 'lightbox', true);
  const hrefs = await photoHrefs(page);
  check(label, 'keyboard: the photo opens and loads', await waitForPhoto(page, hrefs[index]));
  await scrollIdle(page, 20);
  const whileOpen = await movement(page, t0, await now(page));
  check(label, 'keyboard: the page behind did not move while the viewer was open', still(whileOpen),
        `${whileOpen.min}..${whileOpen.max} ${whileOpen.path}`);
  await pressClose(page, 'lightbox', 'escape');
  await scrollIdle(page);
  const after = await snapshot(page);
  check(label, 'keyboard: position kept and focus back on the photo', Math.abs(after.y - yBefore) <= 2 && after.focusLinkIndex === index,
        `${yBefore} -> ${after.y}, focus ${after.focusLinkIndex}`);
}

// Playback analytics with a real file: play, 25, 50, 75, complete and close, each once and in
// order, with the variant, duration and language the page should report. Played at 4x speed to
// keep the run short; the milestones follow currentTime, so the speed does not change them.
async function milestones(h, label, expectVariant) {
  const { page } = h;
  await outsideDialogs(page, 'bring the video poster into view');
  await page.locator('[data-video-open]').scrollIntoViewIfNeeded();
  await page.click('[data-video-open]');
  await dialogOpen(page, 'brand-video-dialog', true);
  // Not caught here: an unexpected exception fails the scenario instead of becoming a SKIP.
  const started = await waitForPlaybackStart(page, 8000);
  const decision = decidePlayback({ ...started, local: LOCAL });
  if (decision.verdict === 'skip') skip(label, 'milestones: real playback', decision.reason);
  else check(label, 'milestones: the video starts playing', decision.verdict === 'play', decision.reason);
  if (decision.verdict !== 'play') {
    await pressClose(page, 'video', 'escape');
    return;
  }
  const duration = await page.evaluate(() => { const p = document.querySelector('[data-video-player]'); p.playbackRate = 4; return p.duration; });
  await page.waitForFunction(() => document.querySelector('[data-video-player]').ended, null, { timeout: Math.ceil(duration / 4 * 1000) + 15000 });
  await pressClose(page, 'video', 'escape');
  // dialog.open turns false at once, but the site sends brand_video_close from the 'close' event,
  // which the browser dispatches a moment later. Wait for it; a timeout leaves the check below to
  // report what is missing, and any other exception propagates.
  await page.waitForFunction(() => window.__events.some((e) => e.name === 'brand_video_close'), null, { timeout: 3000 })
    .catch((e) => { if (e.name !== 'TimeoutError') throw e; });
  const sent = await page.evaluate(() => window.__events.filter((e) => e.name.indexOf('brand_video_') === 0));
  const names = sent.map((e) => e.name);
  const expected = ['brand_video_play', 'brand_video_25', 'brand_video_50', 'brand_video_75', 'brand_video_complete', 'brand_video_close'];
  check(label, 'milestones: play, 25, 50, 75, complete, close, once each and in order', JSON.stringify(names) === JSON.stringify(expected), JSON.stringify(names));
  const cfg = h.video.cfg[expectVariant];
  const lang = await page.evaluate(() => document.documentElement.lang);
  const path = await page.evaluate(() => location.pathname);
  const bad = sent.filter((e) => e.params.video_variant !== expectVariant || e.params.video_duration !== cfg.seconds
    || e.params.language !== lang || e.params.page_path !== path);
  check(label, `milestones: every event reports ${expectVariant}, ${cfg.seconds}s, ${lang}, ${path}`, bad.length === 0,
        JSON.stringify(bad.map((e) => [e.name, e.params])));
}

// ------------------------------------------------------------------ footer
async function footerMatrix(browser, path) {
  const label = `footer ${path}`;
  const context = await newContext(browser, { viewport: { width: 1366, height: 800 }, hasTouch: true });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.addInitScript(instrument);
  await page.goto(BASE + path);
  const steps = [
    ['load, desktop 1366x800', null, 'open'],
    ['narrow landscape 600x400', { width: 600, height: 400 }, 'folded'],
    ['back to desktop 1366x800', { width: 1366, height: 800 }, 'open'],
    ['narrow portrait 400x800', { width: 400, height: 800 }, 'folded'],
    ['rotate to 800x400', { width: 800, height: 400 }, 'open'],
    ['rotate back to 400x800', { width: 400, height: 800 }, 'folded'],
    ['rotate to phone landscape 620x380', { width: 620, height: 380 }, 'folded'],
    ['tablet landscape 1024x768', { width: 1024, height: 768 }, 'open'],
    ['tablet portrait 768x1024', { width: 768, height: 1024 }, 'open'],
  ];
  const state = () => page.evaluate(() => Array.from(document.querySelectorAll('.foot__group')).map((g) => ({
    open: g.open, tabindex: g.querySelector('summary').getAttribute('tabindex'),
  })));
  for (const [name, size, expected] of steps) {
    if (size) {
      await page.setViewportSize(size);
      // Wait for the expected state rather than a fixed time; a timeout simply leaves it to the check.
      await page.waitForFunction((exp) => {
        const g = Array.from(document.querySelectorAll('.foot__group'));
        return g.length && g.every((x) => (exp === 'open') === x.open);
      }, expected, { timeout: 2000 }).catch(() => {});
    }
    const groups = await state();
    const ok = groups.length > 0 && groups.every((g) => expected === 'open'
      ? g.open && g.tabindex === '-1'
      : !g.open && g.tabindex === null);
    check(label, `footer: ${name} -> ${expected}`, ok, JSON.stringify(groups));
  }
  const hasVideo = await page.evaluate(() => !!document.getElementById('brand-video-data'));
  const hasBadge = await page.evaluate(() => !!document.querySelector('[data-video-badge]'));
  if (hasVideo && !hasBadge) skip(label, 'video badge follows the orientation', 'this page prints no duration badge');
  if (hasVideo && hasBadge) {
    const badges = await page.evaluate(() => {
      const cfg = JSON.parse(document.getElementById('brand-video-data').textContent);
      return { landscape: cfg.landscape && cfg.landscape.badge, portrait: cfg.portrait && cfg.portrait.badge };
    });
    const badgeIs = async (text) => page.waitForFunction((t) => (document.querySelector('[data-video-badge]') || {}).textContent === t, text, { timeout: 2000 }).then(() => true, () => false);
    await page.setViewportSize({ width: 400, height: 800 });
    check(label, 'video badge: portrait phone shows the portrait length', await badgeIs(badges.portrait || badges.landscape));
    await page.setViewportSize({ width: 1366, height: 800 });
    check(label, 'video badge: desktop shows the landscape length', await badgeIs(badges.landscape || badges.portrait));
  }
  check(label, 'no JavaScript errors', errors.length === 0, errors.join(' | '));
  await context.close();
}

// ------------------------------------------------------------------ run
async function scenario(browser, label, contextOptions, path, body) {
  const h = await openPage(browser, contextOptions, path);
  try { await body(h); } catch (e) { check(label, 'scenario ran to the end', false, e.message.split('\n')[0]); }
  check(label, 'no JavaScript errors', h.errors.length === 0, h.errors.join(' | '));
  const stub = await h.page.evaluate(() => !!(window.gtag && window.gtag.__stub)).catch(() => false);
  check(label, 'analytics stub still in place (no real tag loaded)', stub);
  await h.context.close();
}

(async () => {
  console.log(`Target: ${BASE} (${LOCAL ? 'local' : 'remote, read-only'}) · groups: ${GROUPS.join(', ')}\n`);
  const browser = await chromium.launch();
  const want = (g) => GROUPS.includes(g);
  const devicesUnderTest = [['desktop', DESKTOP], ['mobile', MOBILE]];
  const languages = [['en', '/'], ['ar', '/ar/']];

  for (const [device, options] of devicesUnderTest) {
    for (const [lang, path] of languages) {
      const ar = lang === 'ar';
      if (want('report')) {
        const closings = LOCAL ? ['button', 'escape', 'backdrop'] : ['button'];
        for (const how of closings) {
          if (device === 'mobile' && how === 'backdrop') continue;   // the phone player fills the screen: no backdrop
          const label = `report steps ${lang} ${device} ${how}`;
          await scenario(browser, label, options, path, async (h) => {
            await videoOpenClose(h, label, how);
            await galleryOpenClose(h, label, how, 1);
          });
        }
      }
      if (want('gallery-first')) {
        const label = `gallery first ${lang} ${device}`;
        await scenario(browser, label, options, path, async (h) => {
          const steps = [
            { name: 'next button', kind: 'button', dir: 1, expect: 1 },
            { name: 'previous button', kind: 'button', dir: -1, expect: -1 },
            { name: 'ArrowRight', kind: 'key', key: 'ArrowRight', expect: ar ? -1 : 1 },
            { name: 'ArrowLeft', kind: 'key', key: 'ArrowLeft', expect: ar ? 1 : -1 },
          ];
          if (device === 'mobile') steps.push({ name: 'swipe left', kind: 'swipe', dx: -120, expect: ar ? -1 : 1 });
          await galleryOpenClose(h, label, 'button', 0, steps);
          await videoOpenClose(h, label, 'escape');       // ...and the video still works normally afterwards
        });
      }
      if (want('repeated')) {
        const label = `repeated ${lang} ${device}`;
        await scenario(browser, label, options, path, async (h) => {
          for (let round = 1; round <= 3; round++) {
            await videoOpenClose(h, `${label} #${round}`, round === 2 ? 'escape' : 'button', round === 3 ? 'space' : 'click');
            await galleryOpenClose(h, `${label} #${round}`, round === 2 ? 'escape' : 'button', round % 4);
          }
        });
      }
      if (want('timing')) {
        const closings = device === 'desktop' ? ['button', 'escape', 'backdrop'] : ['button', 'escape'];
        for (const [i, delay] of DELAYS.entries()) {
          const videoClose = closings[i % closings.length];
          const label = `timing ${lang} ${device} ${delay}ms after video ${videoClose}`;
          await scenario(browser, label, options, path, (h) => closeThenGallery(h, label, delay, videoClose));
        }
      }
      if (want('keyboard')) {
        const label = `keyboard ${lang} ${device}`;
        await scenario(browser, label, options, path, (h) => keyboardToPhoto(h, label));
      }
    }
  }
  if (want('milestones')) {
    // One of each cut: a desktop gets the landscape file, a phone held upright the portrait one.
    await scenario(browser, 'milestones en desktop', DESKTOP, '/', (h) => milestones(h, 'milestones en desktop', 'landscape'));
    if (LOCAL) await scenario(browser, 'milestones ar mobile', MOBILE, '/ar/', (h) => milestones(h, 'milestones ar mobile', 'portrait'));
  }
  if (want('footer')) {
    await footerMatrix(browser, '/');
    await footerMatrix(browser, '/ar/');
    await footerMatrix(browser, '/about/');   // control: no brand video on this page
  }
  await browser.close();

  check('run', `no analytics or write request left the browser (${guard.blocked} blocked)`, guard.leaked.length === 0, guard.leaked.join(' | '));

  // Report: per scenario, then the failed and skipped checks in full.
  const byScenario = new Map();
  for (const r of results) {
    const key = r.scenario.replace(/ #\d+$/, '');
    const s = byScenario.get(key) || { pass: 0, fail: 0, skip: 0 };
    s[r.status]++;
    byScenario.set(key, s);
  }
  for (const [name, s] of byScenario) {
    const status = s.fail ? 'FAIL' : s.pass ? 'PASS' : 'SKIP';
    console.log(`${status}  ${name.padEnd(46)} ${s.pass}/${s.pass + s.fail}${s.skip ? `  (${s.skip} skipped)` : ''}`);
  }
  const failures = results.filter((r) => r.status === 'fail');
  const skipped = results.filter((r) => r.status === 'skip');
  if (failures.length) {
    console.log('\nFailed checks:');
    for (const f of failures) console.log(`  [${f.scenario}] ${f.name}${f.detail ? '  (' + f.detail + ')' : ''}`);
  }
  if (skipped.length) {
    console.log('\nSkipped:');
    for (const s of skipped) console.log(`  [${s.scenario}] ${s.name}  (${s.detail})`);
  }
  console.log(`\nAnalytics and write requests: ${guard.blocked} blocked in the browser, ${guard.leaked.length} completed.`);
  const passed = results.filter((r) => r.status === 'pass').length;
  console.log(`\n${passed}/${passed + failures.length} checks passed${skipped.length ? `, ${skipped.length} skipped` : ''}`);
  process.exit(failures.length ? 1 : 0);
})();
