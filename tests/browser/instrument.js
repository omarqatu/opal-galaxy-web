/*
 * In-page instrumentation for the browser regression run. Installed with page.addInitScript before
 * any of the site's own scripts, it records:
 *
 *   window.__calls    every scrollTo / scrollBy / scroll / scrollIntoView, every focus() (with its
 *                     options) and every dialog showModal / close, with a timestamp, the scroll
 *                     position, and the line of the site's own script that made it, if any. Names
 *                     with a content hash (site.<hash>.js, as production serves them) are recognised.
 *   window.__samples  the scroll position at every animation frame where it changed, so movement
 *                     is seen frame by frame and not only at the moments a check happens to look.
 *   window.__events   what the site hands to Google Analytics, through a gtag stub. The real tag
 *                     and analytics.js are blocked by the runner, so the stub is never replaced.
 *
 * and provides window.__now() and window.__scrollIdle(frames, timeoutMs), which resolves once the
 * scroll position has not changed for that many consecutive frames.
 */
'use strict';

function instrument() {
  const t0 = performance.now();
  const now = () => Math.round(performance.now() - t0);
  const SITE_SCRIPT = /\/static\/js\/site(\.[0-9a-f]+)?\.js/;
  const where = () => {
    const line = (new Error().stack || '').split('\n').find((l) => SITE_SCRIPT.test(l));
    return line ? line.trim().replace(/^at /, '').replace(/https?:\/\/[^/]+/, '').replace(/site\.[0-9a-f]+\.js/, 'site.js') : '';
  };
  const name = (el) => !el ? 'null' : el === window ? 'window' : el === document.body ? 'BODY'
    : el.tagName + (typeof el.className === 'string' && el.className ? '.' + el.className.split(' ')[0] : '')
      + (el.id ? '#' + el.id : '');

  window.__now = now;
  window.__calls = [];
  window.__samples = [{ t: 0, y: Math.round(scrollY) }];
  window.__events = [];
  window.gtag = function () { if (arguments[0] === 'event') window.__events.push({ t: now(), name: arguments[1], params: arguments[2] || {} }); };
  window.gtag.__stub = true;

  const wrap = (proto, method, kind) => {
    const original = proto[method];
    if (typeof original !== 'function') return;
    proto[method] = function () {
      const args = Array.from(arguments);
      window.__calls.push({
        t: now(), kind, target: name(this), y: Math.round(scrollY), from: where(),
        args: JSON.stringify(args.map((a) => (a && typeof a === 'object' && !(a instanceof Element)) ? a : (a instanceof Element ? name(a) : a))),
        preventScroll: kind === 'focus' && !!(args[0] && args[0].preventScroll),
      });
      return original.apply(this, arguments);
    };
  };
  ['scrollTo', 'scrollBy', 'scroll'].forEach((m) => { wrap(window, m, 'scroll'); wrap(Element.prototype, m, 'scroll'); });
  wrap(Element.prototype, 'scrollIntoView', 'scroll');
  wrap(HTMLElement.prototype, 'focus', 'focus');
  wrap(HTMLDialogElement.prototype, 'showModal', 'showModal');
  wrap(HTMLDialogElement.prototype, 'close', 'close');

  let last = Math.round(scrollY);
  const frame = () => {
    const y = Math.round(scrollY);
    if (y !== last) { window.__samples.push({ t: now(), y }); last = y; }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);

  window.__scrollIdle = (frames, timeoutMs) => new Promise((resolve) => {
    let still = 0, previous = Math.round(scrollY);
    const started = performance.now();
    const tick = () => {
      const y = Math.round(scrollY);
      still = y === previous ? still + 1 : 0;
      previous = y;
      if (still >= frames) resolve({ idle: true, y });
      else if (performance.now() - started > timeoutMs) resolve({ idle: false, y });
      else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

// Requests that must never leave the test browser: Google's tag and collection endpoints, the
// site's analytics.js (hashed or not), Cloudflare's beacon, and the site's own click log.
const ANALYTICS = /googletagmanager\.com|google-analytics\.com|analytics\.google\.com|doubleclick\.net|cloudflareinsights\.com|\/static\/js\/analytics(\.[0-9a-f]+)?\.js|\/api\/click-log\//;

module.exports = { instrument, ANALYTICS };
