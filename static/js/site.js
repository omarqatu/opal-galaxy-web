/* Opal Galaxy — small progressive enhancements. The site works without JS. */
(function () {
  'use strict';
  var burger = document.getElementById('burger'), menu = document.getElementById('menu');
  var drops = document.querySelectorAll('.nav-drop');
  var closeDrops = function (except) {
    Array.prototype.forEach.call(drops, function (d) { if (d !== except) d.removeAttribute('open'); });
  };
  var setMenu = function (open) {
    menu.classList.toggle('open', open);
    burger.setAttribute('aria-expanded', open ? 'true' : 'false');
    document.documentElement.classList.toggle('menu-open', open);
    if (!open) closeDrops();
  };
  if (burger && menu) {
    burger.addEventListener('click', function () { setMenu(!menu.classList.contains('open')); });
    menu.addEventListener('click', function (e) { if (e.target.closest('a')) setMenu(false); });
  }

  // Dropdown menus are native <details>: they open with click, touch, Enter and Space, and work
  // without JavaScript. Here: one open at a time (on every screen size), Escape and outside clicks
  // close, a menu closes when keyboard focus leaves it, and on a device with a mouse they also open
  // on hover, with a short grace period so a slow or slightly-off pointer path does not close them.
  var desktop = window.matchMedia('(min-width: 1181px)');
  var canHover = window.matchMedia('(hover: hover) and (pointer: fine)');
  Array.prototype.forEach.call(drops, function (d) {
    d.addEventListener('toggle', function () { if (d.open) closeDrops(d); });
    var hovering = false, leaving = 0;
    d.parentNode.addEventListener('mouseenter', function () {
      clearTimeout(leaving);
      if (desktop.matches && canHover.matches) { hovering = true; closeDrops(d); d.setAttribute('open', ''); }
    });
    d.parentNode.addEventListener('mouseleave', function () {
      if (!hovering) return;
      leaving = setTimeout(function () { hovering = false; d.removeAttribute('open'); }, 150);
    });
    d.addEventListener('focusout', function (e) {
      if (desktop.matches && e.relatedTarget && !d.contains(e.relatedTarget)) d.removeAttribute('open');
    });
    // A mouse click on a menu that hover has already opened keeps it open instead of closing it.
    d.querySelector('summary').addEventListener('click', function (e) {
      if (hovering && d.open && e.detail > 0) e.preventDefault();
    });
  });
  document.addEventListener('click', function (e) {
    if (desktop.matches && !e.target.closest('.nav-drop')) closeDrops();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    var openDrop = document.querySelector('.nav-drop[open]');
    if (openDrop && desktop.matches) { openDrop.removeAttribute('open'); openDrop.querySelector('summary').focus(); return; }
    if (menu && menu.classList.contains('open')) { setMenu(false); burger.focus(); }
  });

  // Hide the mobile action bar while the quote form is on screen.
  var mbar = document.getElementById('mbar'), contact = document.getElementById('contact');
  if (mbar && contact && 'IntersectionObserver' in window) {
    new IntersectionObserver(function (es) { mbar.classList.toggle('hide', es[0].isIntersecting); },
      { threshold: 0.15 }).observe(contact);
  }

  // Only offer brands that actually supply the chosen product.
  var unit = document.getElementById('f-unit'), brand = document.getElementById('f-brand');
  function filterBrands() {
    if (!unit || !brand) return;
    var opt = unit.selectedOptions[0], ids = opt && opt.dataset.brands ? opt.dataset.brands.split(' ') : null;
    Array.prototype.forEach.call(brand.options, function (o) {
      o.hidden = !!(ids && o.value && o.value !== 'other' && ids.indexOf(o.value) === -1);
    });
    if (brand.selectedOptions[0] && brand.selectedOptions[0].hidden) brand.value = '';
  }
  function filterUnits() {
    if (!unit || !brand || unit.value) return;
    var b = brand.value;
    var supplies = function (o) { return o.dataset.brands !== undefined && o.dataset.brands.split(' ').indexOf(b) !== -1; };
    // A brand with no catalogue rows yet must not empty the product list.
    var known = Array.prototype.some.call(unit.options, supplies);
    Array.prototype.forEach.call(unit.options, function (o) {
      o.hidden = !!(known && b && b !== 'other' && o.dataset.brands !== undefined && !supplies(o));
    });
  }
  if (unit) { unit.addEventListener('change', filterBrands); filterBrands(); }
  if (brand) { brand.addEventListener('change', filterUnits); filterUnits(); }

  // Header: a quiet shadow once the page has scrolled.
  var header = document.getElementById('site-header');
  if (header) {
    var onScroll = function () { header.classList.toggle('is-scrolled', window.scrollY > 8); };
    window.addEventListener('scroll', onScroll, { passive: true }); onScroll();
  }

  // Scroll reveal. Content is visible by default; CSS hides [data-reveal] only when the
  // "js" class is set and the visitor has not asked for reduced motion.
  var targets = document.querySelectorAll('[data-reveal]');
  if (targets.length) {
    if ('IntersectionObserver' in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add('is-in'); io.unobserve(e.target); } });
      }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
      Array.prototype.forEach.call(targets, function (t) { io.observe(t); });
    } else {
      Array.prototype.forEach.call(targets, function (t) { t.classList.add('is-in'); });
    }
  }

  // Footer link groups: folded on phones, always open (and not toggles) on wider screens.
  // Without JavaScript they are simply open everywhere. In its own scope, like the gallery and the
  // brand video below: they all live in this one function, and a shared name would be one variable.
  (function () {
    var footerGroups = document.querySelectorAll('.foot__group');
    if (!footerGroups.length) return;
    var footerPhoneQuery = window.matchMedia('(max-width: 640px)');
    var syncFooterGroups = function () {
      Array.prototype.forEach.call(footerGroups, function (group) {
        var summary = group.querySelector('summary');
        if (footerPhoneQuery.matches) { group.removeAttribute('open'); summary.removeAttribute('tabindex'); }
        else { group.setAttribute('open', ''); summary.setAttribute('tabindex', '-1'); }
      });
    };
    syncFooterGroups();
    if (footerPhoneQuery.addEventListener) footerPhoneQuery.addEventListener('change', syncFooterGroups);
  })();

  // Technical panels on brand and category pages: all open by default (and without JavaScript);
  // on phones only the first stays open so a long page is easy to scan.
  var panels = document.querySelectorAll('.tech');
  if (panels.length > 1 && window.matchMedia('(max-width: 640px)').matches && !location.hash) {
    Array.prototype.forEach.call(panels, function (t, i) { if (i > 0) t.removeAttribute('open'); });
  }
  // A link to a panel (#cat-vrf, #brand-carrier) opens it.
  var openTarget = function () {
    var t = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
    if (t && t.classList.contains('tech')) t.setAttribute('open', '');
  };
  window.addEventListener('hashchange', openTarget); openTarget();

  // Gallery viewer. Without JavaScript each photo is a plain link to the larger image.
  (function () {
    var viewer = document.getElementById('lightbox'), photoLinks = document.querySelectorAll('[data-lightbox]');
    if (!viewer || !photoLinks.length || typeof viewer.showModal !== 'function') return;
    var viewerImage = viewer.querySelector('img'), viewerCaption = viewer.querySelector('figcaption');
    var viewerCount = viewer.querySelector('.lightbox__count');
    var currentIndex = 0, openedFrom = null;
    var showPhoto = function (index) {
      currentIndex = (index + photoLinks.length) % photoLinks.length;
      var link = photoLinks[currentIndex], thumb = link.querySelector('img');
      viewerImage.src = link.href; viewerImage.alt = thumb ? thumb.alt : ''; viewerCaption.textContent = link.dataset.caption || '';
      if (viewerCount) viewerCount.textContent = (currentIndex + 1) + ' / ' + photoLinks.length;
      new Image().src = photoLinks[(currentIndex + 1) % photoLinks.length].href;   // warm the next photo
    };
    Array.prototype.forEach.call(photoLinks, function (link, index) {
      link.addEventListener('click', function (e) { e.preventDefault(); openedFrom = link; showPhoto(index); viewer.showModal(); });
    });
    viewer.addEventListener('click', function (e) {
      var button = e.target.closest('button');
      if (button && button.dataset.step) showPhoto(currentIndex + Number(button.dataset.step));
      else if (button || e.target === viewer) viewer.close();
    });
    viewer.addEventListener('keydown', function (e) {
      var rtl = document.documentElement.dir === 'rtl';
      if (e.key === 'ArrowRight') showPhoto(currentIndex + (rtl ? -1 : 1));
      if (e.key === 'ArrowLeft') showPhoto(currentIndex + (rtl ? 1 : -1));
    });
    // Swipe on touch screens: towards the reading direction's end for the next photo.
    var swipeStartX = null, swipeStartY = 0;
    viewer.addEventListener('touchstart', function (e) {
      swipeStartX = e.touches.length === 1 ? e.touches[0].clientX : null; swipeStartY = e.touches[0].clientY;
    }, { passive: true });
    viewer.addEventListener('touchend', function (e) {
      if (swipeStartX === null) return;
      var touch = e.changedTouches[0], dx = touch.clientX - swipeStartX, dy = touch.clientY - swipeStartY;
      swipeStartX = null;
      if (photoLinks.length < 2 || Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
      showPhoto(currentIndex + ((dx < 0) !== (document.documentElement.dir === 'rtl') ? 1 : -1));
    }, { passive: true });
    viewer.classList.toggle('is-single', photoLinks.length < 2);
    // Focus goes back to the photo that was opened, without scrolling: the visitor stays where they were.
    viewer.addEventListener('close', function () {
      viewerImage.removeAttribute('src');
      if (openedFrom) openedFrom.focus({ preventScroll: true });
    });
  })();

  // Where the visitor came from, kept for the browser session and never overwritten (first touch):
  // the landing page, the referrer and the campaign parameters. Sent with every logged click.
  var store = null, mem = {};
  try { store = window.sessionStorage; store.setItem('og_t', '1'); store.removeItem('og_t'); } catch (e) { store = null; }
  var keep = function (key, make) {
    var v = (store && store.getItem(key)) || mem[key];
    if (!v) { v = make(); mem[key] = v; if (store) { try { store.setItem(key, v); } catch (e) {} } }
    return v;
  };
  var rand = function (alphabet, n) {
    var out = '', bytes = null, i;
    if (window.crypto && crypto.getRandomValues) { bytes = new Uint8Array(n); crypto.getRandomValues(bytes); }
    for (i = 0; i < n; i++) out += alphabet.charAt((bytes ? bytes[i] : Math.floor(Math.random() * 256)) % alphabet.length);
    return out;
  };
  var CAMPAIGN = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'gclid'];
  var firstTouch = function () {
    try {
      return JSON.parse(keep('og_touch', function () {
        var t = { landing_url: location.href, referrer: document.referrer || '' }, q = null;
        try { q = new URLSearchParams(location.search); } catch (e) {}
        CAMPAIGN.forEach(function (k) { t[k] = (q && q.get(k)) || ''; });
        return JSON.stringify(t);
      }));
    } catch (e) { return {}; }
  };
  firstTouch();
  // Correlation only, not secrets: one id per browser session, one short code per page view. The code
  // has no 0/O or 1/I and ends the WhatsApp message, so a conversation can be matched to its click.
  var sessionId = keep('og_sid', function () { return rand('abcdefghijklmnopqrstuvwxyz0123456789', 20); });
  var refCode = rand('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', 4);

  // Quote form: the same first touch and codes travel with the request, in hidden fields. They are
  // filled in again at the moment of sending. Nothing here checks or blocks a field: the browser's
  // own "required" on the phone number is the only client-side rule, and the server decides the rest.
  var quoteForm = document.getElementById('quote');
  var fillTracking = function () {
    if (!quoteForm) return;
    var touch = firstTouch();
    touch.ref_code = refCode; touch.session_id = sessionId;
    Array.prototype.forEach.call(quoteForm.querySelectorAll('input[data-track]'), function (input) {
      input.value = touch[input.name] || '';
    });
  };
  if (quoteForm) {
    fillTracking();
    quoteForm.addEventListener('submit', fillTracking);
    // The security check (Cloudflare Turnstile) is loaded only when the visitor gets near the form.
    var checkSrc = quoteForm.getAttribute('data-turnstile-src'), checkLoaded = false;
    var loadCheck = function () {
      if (checkLoaded || !checkSrc) return;
      checkLoaded = true;
      var script = document.createElement('script');
      script.src = checkSrc; script.async = true; script.defer = true;
      document.head.appendChild(script);
    };
    if (checkSrc) {
      quoteForm.addEventListener('focusin', loadCheck);
      if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (es, io) { if (es[0].isIntersecting) { loadCheck(); io.disconnect(); } },
          { rootMargin: '600px 0px' }).observe(quoteForm);
      } else { loadCheck(); }
    }
  }

  // Google Analytics events, sent next to the site's own logging and only where the tag is loaded.
  // They carry nothing the visitor typed: the page's product, brand and language, or the reference code and path.
  var track = function (name, params) {
    try { if (typeof window.gtag === 'function') window.gtag('event', name, params); } catch (e) {}
  };
  var saved = document.querySelector('[data-lead-event]');   // printed once, after a request was really saved
  if (saved) {
    track('generate_lead', {
      page_product: saved.getAttribute('data-page-product') || '',
      page_brand: saved.getAttribute('data-page-brand') || '',
      language: saved.getAttribute('data-language') || ''
    });
  }

  // WhatsApp and call buttons. The click is logged with a beacon and never waited for: if logging
  // fails, or is blocked, the visitor still reaches WhatsApp or the dialler exactly as fast.
  var logClick = function (channel) {
    try {
      var data = new URLSearchParams(), touch = firstTouch();
      Object.keys(touch).forEach(function (k) { data.append(k, touch[k]); });
      data.append('channel', channel); data.append('ref_code', refCode);
      data.append('session_id', sessionId); data.append('page_url', location.href);
      if (!(navigator.sendBeacon && navigator.sendBeacon('/api/click-log/', data)) && window.fetch) {
        fetch('/api/click-log/', { method: 'POST', body: data, keepalive: true, credentials: 'omit' }).catch(function () {});
      }
    } catch (e) {}
  };
  // The WhatsApp number is not in any link: the address is built here, at the moment of the click,
  // from the number on <body> and the button's message, and the browser then follows it as usual.
  var onContact = function (e) {
    var a = e.target.closest ? e.target.closest('a[data-wa], a[data-call]') : null;
    if (!a || (e.type === 'auxclick' && e.button !== 1)) return;
    var wa = a.hasAttribute('data-wa');
    if (wa) {
      var number = document.body.getAttribute('data-wa-number');
      if (!number) return;
      a.href = 'https://wa.me/' + number + '?text=' + encodeURIComponent((a.getAttribute('data-wa-text') || '') + '\n#' + refCode);
      a.target = '_blank';
    }
    if (e.type !== 'contextmenu') {
      logClick(wa ? 'whatsapp' : 'call');
      track(wa ? 'whatsapp_click' : 'call_click', { ref_code: refCode, page_path: location.pathname });
    }
  };
  ['click', 'auxclick', 'contextmenu'].forEach(function (type) { document.addEventListener(type, onContact, true); });

  // Brand video on the home page. Nothing is downloaded until the visitor presses play: the file
  // addresses sit in a JSON block, and a <source> is built at that moment and taken away again when
  // the window closes. Without JavaScript the poster stays a plain link to the file.
  (function () {
    var videoData = document.getElementById('brand-video-data');
    var videoBox = document.getElementById('brand-video-dialog');
    var videoOpener = document.querySelector('[data-video-open]');
    if (!videoData || !videoBox || !videoOpener || typeof videoBox.showModal !== 'function') return;
    var cfg = {};
    try { cfg = JSON.parse(videoData.textContent) || {}; } catch (e) { cfg = {}; }
    var player = videoBox.querySelector('[data-video-player]');
    var note = videoBox.querySelector('[data-video-note]');
    var retry = videoBox.querySelector('[data-video-retry]');
    var badge = document.querySelector('[data-video-badge]');
    var portraitPhoneQuery = window.matchMedia(cfg.mobileQuery || '(max-width: 640px) and (orientation: portrait)');
    var variant = null, pageY = 0, marks = {}, playerIsOpen = false;

    // A phone held upright gets the portrait cut when there is one; everything else, and a missing
    // file on either side, falls back to whichever cut exists.
    var choose = function () {
      if (portraitPhoneQuery.matches && cfg.portrait) return cfg.portrait;
      return cfg.landscape || cfg.portrait || null;
    };
    // The badge follows the file that would actually play — but never changes under an open player,
    // so turning the phone mid-video leaves the picture and the badge alone.
    var syncBadge = function () {
      var next = choose();
      if (playerIsOpen || !badge || !next) return;
      badge.textContent = next.badge || '';
      badge.hidden = !next.badge;
    };
    if (portraitPhoneQuery.addEventListener) portraitPhoneQuery.addEventListener('change', syncBadge);
    else if (portraitPhoneQuery.addListener) portraitPhoneQuery.addListener(syncBadge);
    syncBadge();

    var sendVideoEvent = function (name, extra) {
      var params = {
        language: document.documentElement.lang || '',
        page_path: location.pathname,
        video_variant: variant ? (variant.portrait ? 'portrait' : 'landscape') : '',
        video_duration: variant ? variant.seconds : 0,
        playback_position: player && player.currentTime ? Math.round(player.currentTime) : 0
      };
      if (extra) { for (var key in extra) { if (Object.prototype.hasOwnProperty.call(extra, key)) params[key] = extra[key]; } }
      track(name, params);
    };
    var say = function (text) { note.textContent = text || ''; note.hidden = !text; };
    var failed = function () {
      say(videoBox.getAttribute('data-msg-error'));
      retry.hidden = false;
      sendVideoEvent('brand_video_error');
    };
    var strip = function () {
      while (player.firstChild) player.removeChild(player.firstChild);
      player.removeAttribute('src');
      player.load();                       // lets go of the file the browser was holding
    };
    var build = function (chosen) {
      strip();
      var source = document.createElement('source');
      source.src = chosen.src;
      source.type = chosen.type || 'video/mp4';
      source.addEventListener('error', failed);
      player.appendChild(source);
      (chosen.tracks || []).forEach(function (t) {
        var track_ = document.createElement('track');
        track_.kind = t.kind; track_.src = t.src; track_.srclang = t.srclang; track_.label = t.label;
        if (t['default']) track_.setAttribute('default', '');
        player.appendChild(track_);
      });
      player.load();
    };
    var start = function () {
      say(videoBox.getAttribute('data-msg-loading'));
      retry.hidden = true;
      build(variant);
      var started = player.play();
      // A refused play() is not an error: the controls are there and the visitor can press play.
      if (started && typeof started['catch'] === 'function') started['catch'](function () { say(''); });
    };
    var openVideo = function () {
      variant = choose();
      if (!variant) return;
      marks = {}; playerIsOpen = true; pageY = window.pageYOffset || document.documentElement.scrollTop || 0;
      document.documentElement.classList.add('vmodal-open');
      videoBox.showModal();
      start();
      sendVideoEvent('brand_video_play');
    };

    videoOpener.setAttribute('role', 'button');     // it opens a window, so it is announced as a button
    videoOpener.addEventListener('click', function (e) { e.preventDefault(); openVideo(); });
    videoOpener.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Spacebar') { e.preventDefault(); openVideo(); }
    });
    retry.addEventListener('click', start);
    videoBox.addEventListener('click', function (e) {
      if (e.target.closest('[data-video-close]') || e.target === videoBox) videoBox.close();
    });
    // Escape and the close button both end here, so everything is put back in one place.
    videoBox.addEventListener('close', function () {
      sendVideoEvent('brand_video_close');
      player.pause(); strip();
      playerIsOpen = false;
      document.documentElement.classList.remove('vmodal-open');
      say(''); retry.hidden = true;
      window.scrollTo(0, pageY);
      videoOpener.focus();
      syncBadge();
    });
    ['playing', 'loadeddata'].forEach(function (name) {
      player.addEventListener(name, function () { say(''); retry.hidden = true; });
    });
    player.addEventListener('error', failed);
    player.addEventListener('timeupdate', function () {
      if (!player.duration || !isFinite(player.duration)) return;
      var percent = (player.currentTime / player.duration) * 100;
      [25, 50, 75].forEach(function (mark) {
        // Once per playback: seeking back and forth cannot send the same milestone twice.
        if (percent >= mark && !marks[mark]) { marks[mark] = 1; sendVideoEvent('brand_video_' + mark); }
      });
    });
    player.addEventListener('ended', function () {
      if (marks.end) return;
      marks.end = 1; sendVideoEvent('brand_video_complete');
    });
    var videoCta = document.querySelector('.brand-video__cta');
    if (videoCta) videoCta.addEventListener('click', function () { sendVideoEvent('brand_video_equipment_click'); });
  })();

  // Remove ?sent= from the address bar once the notice is shown.
  if (/[?&]sent=/.test(location.search) && history.replaceState) {
    history.replaceState(null, '', location.pathname + location.hash);
  }
})();
