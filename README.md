# Opal Galaxy — website (Wagtail)

Dynamic build of the Opal Galaxy Air Condition Trading L.L.C site. Content and design come from the approved static preview (`omarqatu/opal-static` v0.7); this repo replaces it once the client approves.

**Stack:** Django 5.2 LTS · Wagtail 7.0 LTS · PostgreSQL · gunicorn + WhiteNoise · Docker image on GHCR · Coolify.

## Structure
| Path | What it is |
|---|---|
| `catalog/` | Brands, product categories (with drafts, revisions and preview), the product × brand matrix (Wagtail snippets), catalogue import |
| `core/` | Home page (with product and brand routes), service page, company settings, contact numbers, leads (quote form) and click log, seed command |
| `templates/`, `static/` | Markup and CSS carried over from the static preview |
| `seed/opal.json` + `seed/images/` | All site content; loaded into an empty database on first start |
| `entrypoint.sh` | Waits for the DB, migrates, seeds (once), creates the admin user (once), starts gunicorn |

## URLs
English at `/`, Arabic at `/ar/`. Pages: `/`, `/products/<slug>/`, `/brands/<slug>/`, `/maintenance/`. Admin: `/admin/`. Also `/robots.txt`, `/sitemap.xml`, `/health`. The quote form posts to `/quote/`. WhatsApp and call clicks are logged at `/api/click-log/`.

## Environment
| Variable | Required | Notes |
|---|---|---|
| `SECRET_KEY` | yes | long random string |
| `DATABASE_URL` | yes | `postgres://user:pass@host:5432/db` (Coolify internal URL) |
| `ALLOWED_HOSTS` | yes | comma-separated domains |
| `CSRF_TRUSTED_ORIGINS` | yes | `https://<domain>` for each domain (form + admin) |
| `SITE_BASE_URL` | yes | `https://<domain>` of this deployment: links in admin emails and the click log's same-origin check. No longer used for canonical or sitemap URLs |
| `INDEXABLE_HOSTS` | — | comma-separated hosts search engines may index, for example `opalgalaxy.ae,www.opalgalaxy.ae`. **Unset: nothing is indexable.** Set only after client approval. See *Search engines* |
| `GA_MEASUREMENT_ID` | — | Google Analytics 4 measurement ID, `G-XXXXXXXXXX`. Unset or malformed: no tag. See *Analytics* |
| `CF_BEACON_TOKEN` | — | Cloudflare Web Analytics beacon token (32 hex characters). Unset or malformed: no beacon. See *Analytics* |
| `CANONICAL_BASE_URL` | — | default `https://opalgalaxy.ae`. The domain in every canonical, hreflang and sitemap URL, whichever host served the request |
| `N8N_LEAD_WEBHOOK_URL` | — | n8n webhook that receives each new lead. Without it (or without the secret) leads are only saved and stay *pending* |
| `N8N_WEBHOOK_SECRET` | with the URL | shared secret for the `X-Opal-Signature` HMAC. A long random string, the same in n8n |
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | yes | Cloudflare Turnstile keys for the quote form. **Missing keys refuse every request** (fails closed). Staging uses Cloudflare's test keys, see *Quote form and leads* |
| `TURNSTILE_BYPASS` | — | local development only: `1` skips Turnstile, and only when `DEBUG=1`. Ignored otherwise. Never set on staging or production |
| `LEAD_MAX_PER_IP_HOUR` | — | default `5`. Quote requests one IP may send per hour |
| `CLICK_LOG_MAX_PER_IP_HOUR` | — | default `30`. Clicks one IP may log per hour; beyond it they are dropped silently |
| `TRUSTED_PROXY_IPS` | — | comma-separated CIDRs of the server's own reverse proxy. Default: loopback and private ranges (Coolify's Traefik on the Docker network). See *Visitor IP* below |
| `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` | — | creates the admin once on first start |

Persistent volume: `/app/data` (uploaded images under `/app/data/media`).

## Search engines
Indexing depends on the host of each request (`core/indexing.py`), not on the deployment:

| | Host listed in `INDEXABLE_HOSTS` | Any other host (staging, previews, unset list) |
|---|---|---|
| `/robots.txt` | crawling allowed; `Disallow` for `/admin/`, `/django-admin/`, `/documents/`, `/quote/`, `/api/`, `/health`, `/styleguide/`; `Sitemap: https://opalgalaxy.ae/sitemap.xml` | `Disallow: /` |
| `X-Robots-Tag` header | not sent | `noindex, nofollow` on every response |
| `<meta name="robots">` | `index, follow` | `noindex, nofollow` |

- The host is compared exactly (lower-case, port ignored): `www.opalgalaxy.ae` must be listed itself, and a
  subdomain that is not listed stays closed. `X-Forwarded-Host` is not read.
- `SITE_NOINDEX` is no longer read. Leaving it set in Coolify does nothing; it can be removed.
- Canonical, hreflang (`en`, `ar`, `x-default`) and `/sitemap.xml` always use `CANONICAL_BASE_URL`
  (`https://opalgalaxy.ae`), on every host. The sitemap is the site's own view (`core/views.py: sitemap_xml`,
  not `wagtail.contrib.sitemaps`): the home page, every published product category, every brand and every
  published page under the home page, each in English and Arabic with hreflang links. `lastmod` is the date
  the page was last published; it is left out where none is recorded (brands, and categories that came from
  the seed and were never published from the admin).
- Draft copy (`?draft=1`, shown on brand and category pages) is for signed-in users with Wagtail admin access
  only. For anyone else `?draft=1` is a 404 on every public URL (`core/middleware.py: DraftAccessMiddleware`),
  also with `DEBUG`. Draft responses and admin previews always carry
  `noindex, nofollow`, on every host.
- 404 pages are always `noindex`. `/styleguide/` exists only on hosts that are not indexable.
- Cloudflare caches per host, so the two answers never mix. Purge the cache after changing `INDEXABLE_HOSTS`.

## Analytics
Two measurement tags, each switched on by its own variable and both printed under the same rule: **only on
public pages served on a host in `INDEXABLE_HOSTS`**. They are never on `/admin/`, `/django-admin/`, admin
previews, `?draft=1` views, the 404 and 500 pages, or any host that is not indexable (staging included). With
`INDEXABLE_HOSTS` empty, neither tag is printed anywhere.

- **Google Analytics 4** (`GA_MEASUREMENT_ID`): `static/js/analytics.js` then Google's `gtag.js`, in `<head>`.
  Set in code: `ads_data_redaction`, Google Signals off, ad personalisation off. `page_location` is the address
  without its query string, except `utm_*` and `gclid`; the referrer is sent without query string.
- **Cloudflare Web Analytics** (`CF_BEACON_TOKEN`): the manual beacon just before `</body>`. No cookies. Keep
  Cloudflare's automatic injection off for the zone, or visits are counted twice.

Events sent to Google Analytics, next to the site's own lead and click logging (which is unchanged):

| Event | When | Parameters |
|---|---|---|
| `generate_lead` | once, on the page shown after a quote request was really saved | `page_product`, `page_brand`, `language` |
| `whatsapp_click`, `call_click` | a click on a WhatsApp or call button | `ref_code`, `page_path` |

No event carries anything the visitor typed (name, phone, notes). The site sends no Content-Security-Policy
header; if one is added, it must allow `https://www.googletagmanager.com`, `https://*.google-analytics.com`,
`https://static.cloudflareinsights.com` and `https://cloudflareinsights.com`.

## Quote form and leads
One form (`templates/includes/contact.html`, form class `core/forms.py: LeadForm`) on every page that shows it;
it posts to `/quote/`. Admin: **Leads** (read-only, filters by date, status and UTM, CSV export), for the Admin
group and superusers.

- **Only the phone is required**, a valid mobile number from any country, in any usual spelling
  (Arabic-Indic digits too), stored as digits in international format with no plus sign —
  `971501234567`, `966501234567`. A number written without a country code is read as a UAE one, so
  `050 123 4567` keeps working exactly as before; anyone abroad writes their own code. Validity is decided
  by `phonenumbers` (Google's libphonenumber), which knows each country's mobile ranges, so landlines and
  numbers outside a real range are refused. The library is pinned exactly in `requirements.txt`: every
  release carries new numbering-plan data, so moving to one is a deliberate change the tests should see.
  Everything is validated on the server; notes or names containing a link are refused; after an error the
  visitor gets the form back with everything they typed.
  This is separate from the **company's own** numbers under Contact settings, which have their own rule.
- **What is stored** (`Lead`): the form fields, the visitor's own product/brand selection, and separately
  `page_product`/`page_brand`, which the server derives from the page the form was sent from (never from a
  hidden field). Also the first-touch attribution (landing URL, referrer, UTM, gclid), page URL, IP, user
  agent, reference code and session id. The last two only correlate a lead with a WhatsApp click: they are
  not secrets and not guaranteed unique.
- **Requests from before this pipeline** (the former *Quote requests*) are all kept, with status *legacy* and
  no notification time. They are never sent to n8n. The old `forwarded` column is kept.
- **Anti-spam.** Cloudflare Turnstile; a honeypot field (bots get a fake success, nothing is saved); the same
  phone within 60 minutes creates no new lead (logged as `DuplicateAttempt`, the visitor is told and offered
  WhatsApp and call); more than `LEAD_MAX_PER_IP_HOUR` requests from one IP in an hour are refused. The
  duplicate and IP rules run under PostgreSQL advisory locks, so simultaneous requests cannot slip past.

### Turnstile keys
- **Staging:** Cloudflare's official always-pass test keys:
  `TURNSTILE_SITE_KEY=1x00000000000000000000AA`, `TURNSTILE_SECRET_KEY=1x0000000000000000000000000000000AA`.
  (To see the refusal path: `2x00000000000000000000AB` with `2x0000000000000000000000000000000AA`.)
- **Production:** real keys from Cloudflare → Turnstile → Add widget (domain `opal-galaxy.com`, mode *Managed*).
- There is no silent bypass: with a key missing the form refuses every request and logs an error.
  The widget's script is loaded from `challenges.cloudflare.com` only when the visitor reaches the form.

### n8n notification
After the lead is committed to the database, it is POSTed as JSON to `N8N_LEAD_WEBHOOK_URL` (timeouts: 3 s to
connect, 10 s to answer). A failure never reaches the visitor and never loses the lead: it stays *pending*.
Click logs and duplicate attempts are never sent. The JSON carries no IP and no user agent.

The n8n workflow **must**:
1. **Verify the signature.** Header `X-Opal-Signature: sha256=<hex>` is the HMAC-SHA256 of the raw request
   body with `N8N_WEBHOOK_SECRET`. Compute it over the raw bytes and reject a mismatch.
2. **Deduplicate on `Idempotency-Key`.** The header carries the lead's UUID (also `id` in the body), the same
   on every attempt. A lead can arrive more than once (for example n8n accepted it but the answer was lost),
   so the workflow must ignore a key it has already processed.
3. Answer `2xx` only when the lead is accepted; any other answer means it is sent again by the cron below.

### Resending (Coolify scheduled task)
`python manage.py resend_unnotified_leads` sends every *pending* lead, oldest first. It is safe to run at any
time and in parallel (`SELECT … FOR UPDATE SKIP LOCKED`); *sent* and *legacy* leads are never touched.
Nothing in the code schedules it. In Coolify → the application → **Scheduled Tasks**, add:

```
CRON_TZ=Asia/Dubai 0 7-23 * * *
```
with the command `python manage.py resend_unnotified_leads` (hourly from 07:00 to 23:00 Dubai time). If
Coolify's schedule field does not accept the `CRON_TZ=` prefix, use the UTC equivalent `0 3-19 * * *`.

### Manual steps for this feature
1. Coolify: set the Turnstile keys (and the n8n variables when the workflow is ready), add the scheduled task.
2. Cloudflare: the rate-limiting rule for `/quote/` and `/api/click-log/` and the origin firewall, see
   *Visitor IP* below.
3. **Purge the Cloudflare cache** after the deploy (Caching → Purge everything): the form's markup and
   `site.js` changed together, and an old cached copy of one with a new copy of the other loses the
   attribution fields. Never cache `/quote/` or pages with `?sent=`.
4. The privacy policy should mention what the form now stores (IP address, browser, visit source). The text
   is Opal's and was not changed.

## Contact settings, WhatsApp and call buttons
- **One source.** Every public contact detail lives in the admin under **Settings → إعدادات التواصل ·
  Contact settings** (`ContactNumbers`), in two tabs: *Contact details* (call number, WhatsApp number and
  its switch, email, address EN/AR, Google Maps link) and *Working hours* (a one-line bilingual summary, the
  weekly schedule, and notes). Every button, link and shown value reads them there. Numbers are digits only
  in international format, no `+` and no leading zero — `971541981593` for a mobile, `97143551234` for a
  landline — and the shown number (`+971 5X XXX XXXX`) is derived from the stored one. «تفعيل زر الواتساب»
  off hides every WhatsApp button. A value left empty hides its row, icon and all.
- **Working hours.** The footer shows the written summary alone. The contact page shows the weekly schedule
  when one has been entered, with today marked and an open/closed line; until then it shows nothing, and the
  site never says it is closed on a guess. Entering or changing a shift asks you to review the summary — the
  two are independent on purpose. See [`docs/contact-settings-transition.md`](docs/contact-settings-transition.md).
- **Company details** keeps the legal name, tagline, licence, footer about text and social links. The contact
  columns it used to hold were moved in `core 0017`–`0019`; the five with no new home are archived under
  `DATA_DIR/archive` and rollback reads them from there.
- **Who can edit.** Members of the **Admin** group (created by migration `core 0015`; add users to it under
  Settings → Users) and superusers. The dashboard shows both numbers with an *Edit* link.
- **After changing a number: purge the Cloudflare cache** (Cloudflare → Caching → Purge everything). The site
  itself has no page cache and serves the new number on the next request, but a copy cached at Cloudflare or in
  a browser can still carry the old one.
- **WhatsApp links.** The number is not written in any link or text: it sits in one data attribute, and the
  script builds `https://wa.me/<number>?text=…` at the moment of the click. The message names the product or
  brand of the page and ends with a short reference code such as `#G7K2`. Call buttons are plain `tel:` links.
- **Click log.** Each click sends a beacon to `/api/click-log/` (admin: **Click log**, read-only, filters, CSV
  export). It never delays or blocks the visitor and never calls the n8n webhook. A click is stored only if the
  `Origin` is this site, the user agent is not a known bot, it is not a repeat (same session, code and channel
  within 10 minutes) and its IP is under the hourly cap. Every other request gets the same empty `204`.
  The reference code and session id are made in the browser to match a click with a conversation: they are
  not secrets and not guaranteed unique.

### Visitor IP
`core/clientip.py`: `CF-Connecting-IP` is believed only when the connection comes from Cloudflare's published
ranges; otherwise the connecting address is used. `X-Forwarded-For` is read in one case only: when gunicorn's
peer is the server's own proxy (`TRUSTED_PROXY_IPS`), its right-most entry, which that proxy wrote itself, says
who connected to the proxy.

Manual steps on the server and in Cloudflare:
1. **Origin firewall:** accept web traffic (ports 80 and 443) only from Cloudflare's ranges
   (<https://www.cloudflare.com/ips/>), so nobody can reach the site around Cloudflare.
2. **Cloudflare rate limiting:** one rule covering `/quote/` and `/api/click-log/` (for example
   `http.request.uri.path in {"/quote/" "/api/click-log/"}`, by IP).
3. **Check after the first deploy:** click a WhatsApp button from a phone on mobile data, then open
   Admin → Click log. The IP must be the phone's public address, not a `10.x`/`172.x` address and not a
   Cloudflare one. A private address there means the proxy does not pass the peer on, and the hourly cap
   would then count all visitors together.
4. When Cloudflare changes its ranges, update the list in `core/clientip.py`.

## Local run
```bash
pip install -r requirements-test.txt     # the application requirements plus what only the tests need
export DEBUG=1 DATABASE_URL=postgres://opal:opal@localhost:5432/opal
python manage.py migrate && python manage.py seed_site && python manage.py runserver
```

## Tests
```bash
python manage.py test --noinput --parallel auto    # the whole suite, one worker per CPU (what CI runs)
python manage.py test --noinput                    # the whole suite in one process
python manage.py test --noinput core.test_leads    # one module; add --parallel 1 to debug with pdb
```
- PostgreSQL 17 only (see `CLAUDE.md`). The suite is the gate in front of build and deploy and always runs whole.
- `manage.py test` loads `opal/test_settings.py`: the same settings with a fast password hasher, and a test
  runner that starts every test with no language activated. Nothing else loads that module; production keeps
  PBKDF2 (`core/test_password_hashing.py` checks it).
- Under `--parallel` each worker has its own database (`test_opal_1`, …) and its own `test-worker-<n>`
  directories under `DATA_DIR` and `MEDIA_ROOT`. `tblib` (in `requirements-test.txt`, not in the image) is what
  lets a worker report a failure.
- A test must not depend on what ran before it: name the language you assert in
  (`translation.override("ar")`), and do not rely on files or cache entries left by another test.
- Measurements and their history: `docs/test-optimization/phase-1-results.md`.

## Catalogue import
```bash
python manage.py import_catalogue data/<brand>.json            # dry run: prints the diff, writes review/<brand>-review.md
python manage.py import_catalogue data/<brand>.json --apply    # saves unpublished drafts; publish in the admin
```
File format and validation rules: `catalog/importer.py` (docstring). The whole file is rejected on any error
(unknown brand/category, missing models or source, more than 12 spec lines or 80 characters per line, prices,
60 Hz data, tons without `tons_stated_in_source`, empty specs without `confirmed_on_quote`). Rows with
`"hold": true` are skipped and listed. The importer never publishes, deletes, creates brands or categories,
or overwrites a category that already has an unpublished draft. Product categories show on the public site
only in their published version; drafts can be previewed in the admin (English and Arabic).

## Deploy
GitHub → Actions → **Run workflow**: tests on PostgreSQL → image to `ghcr.io/omarqatu/opal-galaxy-web` → Coolify deploy webhook.

Omar Digital · 2026
