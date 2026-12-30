// Did the brand video start playing, and if not, is that a failure or an expected skip?
//
// The milestones group needs a video that really plays. Locally, fixture.py uploads tiny stand-in
// files by default; they cannot play, and that alone is the one case that may be reported as SKIP.
// The rules:
//   - SKIP only on a local run, and only when the file the player loaded is one fixture.py named
//     as a placeholder (PLACEHOLDER_PREFIX). Nothing is inferred from a timeout or an error code.
//   - Any other video that errors or never starts is a FAIL, on every run, production included.
//   - An unexpected exception (Playwright, the page closing, a script error) is not an outcome:
//     waitForPlaybackStart lets it propagate, so the scenario fails with it.

// Must match fixture.py's PLACEHOLDER_PREFIX.
const PLACEHOLDER_PREFIX = 'opal-browser-placeholder-';

function isPlaceholderUrl(url) {
  if (!url) return false;
  let path;
  try { path = new URL(url, 'http://localhost').pathname; } catch (e) { return false; }
  const name = decodeURIComponent(path.split('/').pop() || '');
  return name.startsWith(PLACEHOLDER_PREFIX);
}

// Resolves { outcome: 'playing' | 'error' | 'timeout', src, detail } from inside the page. It does
// not catch: if page.evaluate itself throws, the caller sees that exception.
async function waitForPlaybackStart(page, timeoutMs, selector = '[data-video-player]') {
  return page.evaluate(([sel, ms]) => new Promise((resolve, reject) => {
    const player = document.querySelector(sel);
    if (!player) { reject(new Error(`no element matches ${sel}`)); return; }
    const state = () => `readyState ${player.readyState}, networkState ${player.networkState}, currentTime ${player.currentTime}`;
    const errorDetail = () => `media error ${player.error.code}${player.error.message ? ` (${player.error.message})` : ''}; ${state()}`;
    let timer; let poll;
    const done = (outcome, detail) => {
      clearTimeout(timer); clearInterval(poll);
      player.removeEventListener('timeupdate', onTime);
      player.removeEventListener('error', onError, true);
      resolve({ outcome, src: player.currentSrc || player.getAttribute('src') || '', detail });
    };
    const onTime = () => { if (player.currentTime > 0) done('playing', state()); };
    // The site's player loads one <source> child. When that fails, the <source> fires the error and
    // the <video> is left with no error object, only networkState NETWORK_NO_SOURCE (3).
    const onError = (event) => {
      if (player.error) { done('error', errorDetail()); return; }
      if (event.target.tagName === 'SOURCE') {
        setTimeout(() => {
          if (player.error) done('error', errorDetail());
          else if (player.networkState === HTMLMediaElement.NETWORK_NO_SOURCE) done('error', `no <source> could be loaded; ${state()}`);
        }, 0);
      }
    };
    player.addEventListener('timeupdate', onTime);
    player.addEventListener('error', onError, true);   // capture: <source> children fire their own
    if (player.currentTime > 0) { done('playing', state()); return; }
    if (player.error) { done('error', errorDetail()); return; }
    // The <source> may have failed before this wait began, so its error event is gone. The browser
    // passes through NETWORK_NO_SOURCE only for a moment while it picks a source; still there on two
    // readings 250 ms apart means no source could be loaded.
    let noSourceSeen = false;
    poll = setInterval(() => {
      const noSource = player.networkState === HTMLMediaElement.NETWORK_NO_SOURCE && player.currentTime === 0;
      if (noSource && noSourceSeen) done('error', player.error ? errorDetail() : `no <source> could be loaded; ${state()}`);
      noSourceSeen = noSource;
    }, 250);
    timer = setTimeout(() => done('timeout', `did not start within ${ms} ms; ${state()}`), ms);
  }), [selector, timeoutMs]);
}

// Turns an outcome into a verdict: { verdict: 'play' | 'skip' | 'fail', reason }.
function decidePlayback({ outcome, src, detail, local }) {
  if (outcome === 'playing') return { verdict: 'play', reason: detail || '' };
  if (outcome !== 'error' && outcome !== 'timeout') {
    throw new Error(`unknown playback outcome ${JSON.stringify(outcome)}`);
  }
  const placeholder = isPlaceholderUrl(src);
  if (local && placeholder) {
    return {
      verdict: 'skip',
      reason: 'local placeholder video (fixture.py stand-in); set OPAL_BROWSER_VIDEO_LANDSCAPE/PORTRAIT for real playback',
    };
  }
  const why = placeholder ? 'a placeholder file on a non-local site' : 'the video';
  return { verdict: 'fail', reason: `${why} did not play (${outcome}: ${detail}); src ${src || '(none)'}` };
}

module.exports = { PLACEHOLDER_PREFIX, isPlaceholderUrl, waitForPlaybackStart, decidePlayback };
