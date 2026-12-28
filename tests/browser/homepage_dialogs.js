/*
 * Browser regression run for the home page's two dialogs (brand video, photo viewer) and the
 * footer's folding link groups. Not part of the Django suite: it drives a real Chromium against a
 * running site. See tests/browser/README.md for how to start one.
 *
 *   node tests/browser/homepage_dialogs.js            # against http://127.0.0.1:8000
 *   OPAL_BASE_URL=http://host:port node tests/browser/homepage_dialogs.js
 *
 * Prints one line per check and a summary; exits 1 if any check fails.
 */
'use strict';
const { chromium, devices } = require('playwright');

const BASE = (process.env.OPAL_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const DESKTOP = { viewport: { width: 1366, height: 800 } };
const MOBILE = devices['Pixel 5'];
const results = [];

function check(scenario, name, pass, detail) {
  results.push({ scenario, name, pass: !!pass, detail: detail || '' });
}

// ------------------------------------------------------------------ page harness
async function openPage(browser, contextOptions, path) {
  const context = await browser.newContext(contextOptions);
  const page = await context.newPage();
  const errors = [];
  const requests = [];
  const responses = new Map();
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => requests.push(r.url()));
  page.on('response', (r) => responses.set(r.url(), r.status()));
  // Routing turns off the HTTP cache in Playwright, so a second play still shows up as a request.
  await context.route('**/*', (route) => route.continue());
  // Records what site.js hands to Google Analytics, without loading the tag.
  await page.addInitScript(() => {
    window.__events = [];
    window.gtag = function () { if (arguments[0] === 'event') window.__events.push(arguments[1]); };
  });
  await page.goto(BASE + path);
  const videoUrls = await page.evaluate(() => {
    const data = document.getElementById('brand-video-data');
    if (!data) return [];
    const cfg = JSON.parse(data.textContent) || {};
    const urls = [];
    [cfg.landscape, cfg.portrait].forEach((v) => {
      if (!v) return;
      urls.push(new URL(v.src, location.href).href);
      (v.tracks || []).forEach((t) => urls.push(new URL(t.src, location.href).href));
    });
    return urls;
  });
  return {
    page, context, errors, responses,
    mark: () => requests.length,
    videoRequestsSince: (mark) => requests.slice(mark).filter((u) => videoUrls.some((v) => u.startsWith(v))),
    events: () => page.evaluate(() => window.__events.slice()),
  };
}

const settle = (page, ms) => page.waitForTimeout(ms || 250);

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
    };
  });
}

// A point on the dialog's backdrop: the element there is the dialog itself, not its content.
async function backdropPoint(page, selector) {
  return page.evaluate((sel) => {
    const dialog = document.querySelector(sel);
    const w = innerWidth, h = innerHeight;
    const candidates = [[w / 2, h - 2], [w / 2, 2], [2, h / 2], [w - 2, h / 2], [2, h - 2], [w - 2, h - 2]];
    for (const [x, y] of candidates) {
      if (document.elementFromPoint(x, y) === dialog) return { x, y };
    }
    return null;
  }, selector);
}

async function closeDialog(page, which, how) {
  const selector = which === 'video' ? '#brand-video-dialog' : '#lightbox';
  if (how === 'escape') await page.keyboard.press('Escape');
  else if (how === 'button') await page.click(which === 'video' ? '[data-video-close]' : '.lightbox__close');
  else {
    const point = await backdropPoint(page, selector);
    if (!point) return false;
    await page.mouse.click(point.x, point.y);
  }
  await settle(page, 700);   // the page scrolls smoothly; let any restoring scroll finish
  return true;
}

async function scrollToGallery(page) {
  await page.evaluate(() => {
    const gallery = document.getElementById('gallery');
    window.scrollTo({ top: gallery.getBoundingClientRect().top + window.scrollY - 120, behavior: 'instant' });
  });
  await settle(page, 400);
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

// ------------------------------------------------------------------ the pieces
async function videoOpenClose(h, label, how, opener) {
  const { page } = h;
  await page.locator('[data-video-open]').scrollIntoViewIfNeeded();
  await settle(page, 400);
  const before = await snapshot(page);
  const mark = h.mark();
  const eventsBefore = (await h.events()).length;
  if (opener === 'space') { await page.focus('[data-video-open]'); await page.keyboard.press(' '); }
  else await page.click('[data-video-open]');
  await settle(page);
  const open = await snapshot(page);
  check(label, 'video: only the video dialog is open', open.videoOpen && !open.lightboxOpen);
  check(label, 'video: focus is inside the video dialog', open.focusInVideo);
  check(label, 'video: page scroll is locked', open.lockClass);
  check(label, 'video: the file is requested on play', h.videoRequestsSince(mark).length > 0);
  const opened = (await h.events()).slice(eventsBefore);
  check(label, 'video: brand_video_play sent once', opened.filter((n) => n === 'brand_video_play').length === 1,
        JSON.stringify(opened));
  const closed = await closeDialog(page, 'video', how);
  if (!closed) { check(label, `video: close via ${how}`, false, 'no backdrop reachable'); return; }
  const after = await snapshot(page);
  check(label, `video: closed via ${how}`, !after.videoOpen && !after.lightboxOpen);
  check(label, 'video: focus back on the poster', after.focusIsPoster);
  check(label, 'video: scroll position restored', Math.abs(after.y - before.y) <= 2, `${before.y} -> ${after.y}`);
  check(label, 'video: source removed, nothing playing', after.playerSources === 0 && after.playerPaused);
  check(label, 'video: scroll lock released', !after.lockClass);
  const all = (await h.events()).slice(eventsBefore);
  check(label, 'video: brand_video_close sent once', all.filter((n) => n === 'brand_video_close').length === 1);
}

// Opens photo `index`, optionally steps through it, closes it, and checks the video was never involved.
async function galleryOpenClose(h, label, how, index, steps) {
  const { page } = h;
  await scrollToGallery(page);
  const links = page.locator('[data-lightbox]');
  const count = await links.count();
  await links.nth(index).scrollIntoViewIfNeeded();   // what click() would do, done before measuring
  await settle(page, 400);
  const before = await snapshot(page);
  const mark = h.mark();
  const eventsBefore = (await h.events()).length;
  await links.nth(index).click();
  await settle(page);

  const hrefs = await page.evaluate(() => Array.from(document.querySelectorAll('[data-lightbox]')).map((a) => a.href));
  const open = await snapshot(page);
  check(label, 'gallery: only the photo viewer is open', open.lightboxOpen && !open.videoOpen);
  check(label, 'gallery: focus is inside the photo viewer', open.focusInLightbox);
  const loaded = await waitForPhoto(page, hrefs[index]);
  check(label, 'gallery: the clicked photo loads (naturalWidth > 0)', loaded);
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
    await settle(page);
    at = (at + step.expect + count) % count;
    const now = await snapshot(page);
    check(label, `gallery: ${step.name} keeps only the viewer open`, now.lightboxOpen && !now.videoOpen);
    check(label, `gallery: ${step.name} shows photo ${at + 1} and it loads`, await waitForPhoto(page, hrefs[at]));
  }

  await closeDialog(page, 'lightbox', how);
  const after = await snapshot(page);
  check(label, `gallery: closed via ${how}, no dialog left open`, !after.lightboxOpen && !after.videoOpen);
  check(label, 'gallery: focus back on the clicked photo', after.focusLinkIndex === index, String(after.focusLinkIndex));
  check(label, 'gallery: scroll position kept', Math.abs(after.y - before.y) <= 2, `${before.y} -> ${after.y}`);
  check(label, 'gallery: no video request', h.videoRequestsSince(mark).length === 0,
        h.videoRequestsSince(mark).join(' '));
  const sent = (await h.events()).slice(eventsBefore).filter((n) => n.indexOf('brand_video_') === 0);
  check(label, 'gallery: no brand_video_* analytics event', sent.length === 0, JSON.stringify(sent));
  check(label, 'gallery: video player untouched', after.playerSources === 0 && after.playerPaused && !after.lockClass);
}

// ------------------------------------------------------------------ footer
async function footerState(page) {
  return page.evaluate(() => Array.from(document.querySelectorAll('.foot__group')).map((g) => ({
    open: g.open, tabindex: g.querySelector('summary').getAttribute('tabindex'),
  })));
}

async function footerMatrix(browser, path) {
  const label = `footer ${path}`;
  const context = await browser.newContext({ viewport: { width: 1366, height: 800 }, hasTouch: true });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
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
  for (const [name, size, expected] of steps) {
    if (size) { await page.setViewportSize(size); await settle(page, 200); }
    const groups = await footerState(page);
    const ok = groups.length > 0 && groups.every((g) => expected === 'open'
      ? g.open && g.tabindex === '-1'
      : !g.open && g.tabindex === null);
    check(label, `footer: ${name} -> ${expected}`, ok, JSON.stringify(groups));
  }
  // The video badge follows the same resizes on the home page and must keep doing so.
  const hasVideo = await page.evaluate(() => !!document.getElementById('brand-video-data'));
  if (hasVideo) {
    const badges = await page.evaluate(() => {
      const cfg = JSON.parse(document.getElementById('brand-video-data').textContent);
      return { landscape: cfg.landscape && cfg.landscape.badge, portrait: cfg.portrait && cfg.portrait.badge };
    });
    const badge = () => page.evaluate(() => document.querySelector('[data-video-badge]').textContent);
    await page.setViewportSize({ width: 400, height: 800 }); await settle(page, 200);
    check(label, 'video badge: portrait phone shows the portrait length', (await badge()) === badges.portrait);
    await page.setViewportSize({ width: 1366, height: 800 }); await settle(page, 200);
    check(label, 'video badge: desktop shows the landscape length', (await badge()) === badges.landscape);
  }
  check(label, 'no JavaScript errors', errors.length === 0, errors.join(' | '));
  await context.close();
}

// ------------------------------------------------------------------ run
async function scenario(browser, label, contextOptions, path, body) {
  const h = await openPage(browser, contextOptions, path);
  try { await body(h); } catch (e) { check(label, 'scenario ran to the end', false, e.message.split('\n')[0]); }
  check(label, 'no JavaScript errors', h.errors.length === 0, h.errors.join(' | '));
  await h.context.close();
}

(async () => {
  const browser = await chromium.launch();
  const devicesUnderTest = [['desktop', DESKTOP], ['mobile', MOBILE]];
  const languages = [['en', '/'], ['ar', '/ar/']];

  for (const [device, options] of devicesUnderTest) {
    for (const [lang, path] of languages) {
      const ar = lang === 'ar';
      for (const how of ['button', 'escape', 'backdrop']) {
        if (device === 'mobile' && how === 'backdrop') continue;   // the phone player fills the screen: no backdrop
        await scenario(browser, `report steps ${lang} ${device} ${how}`, options, path, async (h) => {
          await videoOpenClose(h, `report steps ${lang} ${device} ${how}`, how);
          await galleryOpenClose(h, `report steps ${lang} ${device} ${how}`, how, 1);
        });
      }
      await scenario(browser, `gallery first ${lang} ${device}`, options, path, async (h) => {
        const steps = [
          { name: 'next button', kind: 'button', dir: 1, expect: 1 },
          { name: 'previous button', kind: 'button', dir: -1, expect: -1 },
          { name: 'ArrowRight', kind: 'key', key: 'ArrowRight', expect: ar ? -1 : 1 },
          { name: 'ArrowLeft', kind: 'key', key: 'ArrowLeft', expect: ar ? 1 : -1 },
        ];
        if (device === 'mobile') steps.push({ name: 'swipe left', kind: 'swipe', dx: -120, expect: ar ? -1 : 1 });
        await galleryOpenClose(h, `gallery first ${lang} ${device}`, 'button', 0, steps);
        // ...and the video still works normally afterwards.
        await videoOpenClose(h, `gallery first ${lang} ${device}`, 'escape');
      });
      await scenario(browser, `repeated ${lang} ${device}`, options, path, async (h) => {
        for (let round = 1; round <= 3; round++) {
          await videoOpenClose(h, `repeated ${lang} ${device} #${round}`, round === 2 ? 'escape' : 'button',
                               round === 3 ? 'space' : 'click');
          await galleryOpenClose(h, `repeated ${lang} ${device} #${round}`, round === 2 ? 'escape' : 'button', round % 4);
        }
      });
    }
  }
  await footerMatrix(browser, '/');
  await footerMatrix(browser, '/ar/');
  await footerMatrix(browser, '/about/');   // control: no brand video on this page
  await browser.close();

  // Report: per scenario, then the failures in full.
  const byScenario = new Map();
  for (const r of results) {
    const key = r.scenario.replace(/ #\d+$/, '');
    const s = byScenario.get(key) || { pass: 0, fail: 0 };
    r.pass ? s.pass++ : s.fail++;
    byScenario.set(key, s);
  }
  for (const [name, s] of byScenario) console.log(`${s.fail ? 'FAIL' : 'PASS'}  ${name.padEnd(36)} ${s.pass}/${s.pass + s.fail}`);
  const failures = results.filter((r) => !r.pass);
  if (failures.length) {
    console.log('\nFailed checks:');
    for (const f of failures) console.log(`  [${f.scenario}] ${f.name}${f.detail ? '  (' + f.detail + ')' : ''}`);
  }
  console.log(`\n${results.length - failures.length}/${results.length} checks passed`);
  process.exit(failures.length ? 1 : 0);
})();
