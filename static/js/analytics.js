/* Google Analytics 4 setup. Loaded only where the server prints it: public pages on an indexable host.
   The measurement ID comes from the data-ga attribute of this script tag.

   Privacy rules, all set here in code:
   - page_location is the address without its query string, except the campaign parameters
     (utm_source, utm_medium, utm_campaign, utm_term, utm_content) and gclid. No fragment.
   - page_referrer is sent without query string or fragment.
   - Google Signals and ad personalisation are off; ads data is redacted. */
(function () {
  var script = document.currentScript, id = script && script.getAttribute('data-ga');
  if (!id) return;
  var KEEP = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'gclid'];
  var cleanLocation = function () {
    var kept = [];
    try {
      new URLSearchParams(location.search).forEach(function (value, key) {
        if (KEEP.indexOf(key) !== -1) kept.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
      });
    } catch (e) {}
    return location.origin + location.pathname + (kept.length ? '?' + kept.join('&') : '');
  };
  var bare = function (url) { return (url || '').split('#')[0].split('?')[0]; };

  window.dataLayer = window.dataLayer || [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag('js', new Date());
  window.gtag('set', 'ads_data_redaction', true);
  window.gtag('set', 'allow_google_signals', false);
  window.gtag('set', 'allow_ad_personalization_signals', false);
  window.gtag('config', id, {
    page_location: cleanLocation(),
    page_referrer: bare(document.referrer),
    allow_google_signals: false,
    allow_ad_personalization_signals: false
  });
})();
