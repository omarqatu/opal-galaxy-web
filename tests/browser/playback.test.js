// Regression tests for playback.js: when may a video that does not play be skipped?
// Run: node --test tests/browser/playback.test.js   (needs Playwright's Chromium; no site, no database)
const test = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { PLACEHOLDER_PREFIX, isPlaceholderUrl, waitForPlaybackStart, decidePlayback } = require('./playback');

const PLACEHOLDER = `/media/documents/${PLACEHOLDER_PREFIX}landscape.mp4`;
const REAL = '/media/documents/browser-landscape-brand-film.mp4';

// ------------------------------------------------------------------ the decision itself
test('placeholder names are recognised only by the fixture prefix', () => {
  assert.equal(isPlaceholderUrl(`http://127.0.0.1:8000${PLACEHOLDER}`), true);
  assert.equal(isPlaceholderUrl(`http://127.0.0.1:8000${PLACEHOLDER}?v=2`), true);
  assert.equal(isPlaceholderUrl(PLACEHOLDER), true);
  assert.equal(isPlaceholderUrl(`http://127.0.0.1:8000${REAL}`), false);
  assert.equal(isPlaceholderUrl('http://127.0.0.1:8000/media/documents/browser-landscape.mp4'), false);   // the old stand-in name
  assert.equal(isPlaceholderUrl('http://x/media/placeholder.mp4'), false);
  assert.equal(isPlaceholderUrl(`http://x/${PLACEHOLDER_PREFIX}dir/real.mp4`), false);   // only the file name counts
  assert.equal(isPlaceholderUrl(''), false);
  assert.equal(isPlaceholderUrl(undefined), false);
});

test('a video that plays is a pass everywhere', () => {
  for (const local of [true, false]) {
    assert.equal(decidePlayback({ outcome: 'playing', src: REAL, detail: '', local }).verdict, 'play');
  }
});

test('only a local placeholder may be skipped', () => {
  for (const outcome of ['error', 'timeout']) {
    assert.equal(decidePlayback({ outcome, src: `http://127.0.0.1:8000${PLACEHOLDER}`, detail: 'x', local: true }).verdict, 'skip');
  }
});

test('a real video that fails to play is a failure, locally and on production', () => {
  for (const local of [true, false]) {
    for (const outcome of ['error', 'timeout']) {
      const d = decidePlayback({ outcome, src: `https://opalgalaxy.ae${REAL}`, detail: 'media error 4', local });
      assert.equal(d.verdict, 'fail', `${outcome}, local=${local}`);
      assert.match(d.reason, new RegExp(outcome));
    }
  }
});

test('a placeholder name on a non-local site is a failure, not a skip', () => {
  const d = decidePlayback({ outcome: 'timeout', src: `https://opalgalaxy.ae${PLACEHOLDER}`, detail: 'x', local: false });
  assert.equal(d.verdict, 'fail');
  assert.match(d.reason, /placeholder file on a non-local site/);
});

test('a failure with no source at all is a failure', () => {
  assert.equal(decidePlayback({ outcome: 'error', src: '', detail: 'x', local: true }).verdict, 'fail');
});

test('an unknown outcome throws instead of being skipped', () => {
  assert.throws(() => decidePlayback({ outcome: undefined, src: PLACEHOLDER, local: true }), /unknown playback outcome/);
  assert.throws(() => decidePlayback({ outcome: 'exception', src: PLACEHOLDER, local: true }), /unknown playback outcome/);
});

test('an exception from Playwright propagates out of waitForPlaybackStart', async () => {
  const page = { evaluate: async () => { throw new Error('Target page, context or browser has been closed'); } };
  await assert.rejects(waitForPlaybackStart(page, 50), /has been closed/);
});

// ------------------------------------------------------------------ in a real Chromium
// A made-up origin. Every request to it is answered by a route, so no network or site is involved.
const ORIGIN = 'http://opal-playback.test';
let browser;
test.before(async () => { browser = await chromium.launch(); });
test.after(async () => { if (browser) await browser.close(); });

async function pageWithVideo(videoPath, respond, { asSource = false } = {}) {
  const context = await browser.newContext();
  await context.route(`${ORIGIN}/**`, async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/') {
      return route.fulfill({ contentType: 'text/html',
        body: asSource   // the site builds its player with one <source> child
          ? `<!doctype html><video data-video-player muted playsinline preload="auto"><source src="${videoPath}" type="video/mp4"></video>`
          : `<!doctype html><video data-video-player muted playsinline preload="auto" src="${videoPath}"></video>` });
    }
    return respond(route);
  });
  const page = await context.newPage();
  await page.goto(`${ORIGIN}/`);
  // Start playback without waiting for play(): its promise never settles while a response stalls.
  await page.evaluate(() => { document.querySelector('[data-video-player]').play().catch(() => {}); });
  return { page, context };
}
// Bytes that start like an MP4 and then are nothing: what fixture.py uploads as a stand-in.
const notAVideo = (route) => route.fulfill({ contentType: 'video/mp4',
  body: Buffer.concat([Buffer.from('\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41', 'binary'), Buffer.alloc(2048, 7)]) });

test('Chromium: an unplayable local placeholder is a SKIP', async () => {
  const { page, context } = await pageWithVideo(PLACEHOLDER, notAVideo);
  const started = await waitForPlaybackStart(page, 5000);
  assert.notEqual(started.outcome, 'playing');
  assert.equal(decidePlayback({ ...started, local: true }).verdict, 'skip');
  await context.close();
});

test('Chromium: the same bytes under a real name are a FAIL, locally and remotely', async () => {
  const { page, context } = await pageWithVideo(REAL, notAVideo);
  const started = await waitForPlaybackStart(page, 5000);
  assert.equal(started.outcome, 'error');
  assert.match(started.detail, /media error/);
  assert.equal(decidePlayback({ ...started, local: true }).verdict, 'fail');
  assert.equal(decidePlayback({ ...started, local: false }).verdict, 'fail');
  await context.close();
});

test('Chromium: a real video in a <source> child (as the site builds it) is a FAIL straight away', async () => {
  const { page, context } = await pageWithVideo(REAL, notAVideo, { asSource: true });
  const started = await waitForPlaybackStart(page, 5000);
  assert.equal(started.outcome, 'error');
  assert.match(started.detail, /no <source> could be loaded|media error/);
  assert.equal(decidePlayback({ ...started, local: true }).verdict, 'fail');
  assert.equal(decidePlayback({ ...started, local: false }).verdict, 'fail');
  await context.close();
});

test('Chromium: a local placeholder in a <source> child is a SKIP', async () => {
  const { page, context } = await pageWithVideo(PLACEHOLDER, notAVideo, { asSource: true });
  const started = await waitForPlaybackStart(page, 5000);
  assert.equal(decidePlayback({ ...started, local: true }).verdict, 'skip');
  await context.close();
});

test('Chromium: a real video that returns 404 is a FAIL', async () => {
  const { page, context } = await pageWithVideo(REAL, (route) => route.fulfill({ status: 404, body: 'not found' }));
  const started = await waitForPlaybackStart(page, 5000);
  assert.equal(started.outcome, 'error');
  assert.equal(decidePlayback({ ...started, local: true }).verdict, 'fail');
  await context.close();
});

test('Chromium: a real video that never arrives is a FAIL (timeout), not a SKIP', async () => {
  const { page, context } = await pageWithVideo(REAL, () => { /* never answered: the response stalls */ });
  const started = await waitForPlaybackStart(page, 1500);
  assert.equal(started.outcome, 'timeout');
  const d = decidePlayback({ ...started, local: true });
  assert.equal(d.verdict, 'fail');
  assert.match(d.reason, /did not start within 1500 ms/);
  await context.close();
});

test('Chromium: a page closed during the wait throws instead of becoming a SKIP', async () => {
  const { page, context } = await pageWithVideo(PLACEHOLDER, () => { /* stalls */ });
  const waiting = waitForPlaybackStart(page, 10000);
  await page.close();
  await assert.rejects(waiting, /closed/);
  await context.close();
});

test('Chromium: a missing player element throws instead of becoming a SKIP', async () => {
  const { page, context } = await pageWithVideo(PLACEHOLDER, notAVideo);
  await assert.rejects(waitForPlaybackStart(page, 1000, '[data-no-such-player]'), /no element matches/);
  await context.close();
});
