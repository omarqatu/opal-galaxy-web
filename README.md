# Opal Galaxy — website (Wagtail)

Dynamic build of the Opal Galaxy Air Condition Trading L.L.C site. Content and design come from the approved static preview (`omarqatu/opal-static` v0.7); this repo replaces it once the client approves.

**Stack:** Django 5.2 LTS · Wagtail 7.0 LTS · PostgreSQL · gunicorn + WhiteNoise · Docker image on GHCR · Coolify.

## Structure
| Path | What it is |
|---|---|
| `catalog/` | Brands, product categories (with drafts, revisions and preview), the product × brand matrix (Wagtail snippets), catalogue import |
| `core/` | Home page (with product and brand routes), service page, company settings, quote requests, seed command |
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
| `SITE_BASE_URL` | yes | `https://<domain>` — canonical, hreflang, sitemap |
| `SITE_NOINDEX` | — | default `1` (preview). Set `0` only after client approval |
| `N8N_QUOTE_WEBHOOK` | — | quote requests are POSTed here as JSON (always saved in the DB too) |
| `CLICK_LOG_MAX_PER_IP_HOUR` | — | default `30`. Clicks one IP may log per hour; beyond it they are dropped silently |
| `TRUSTED_PROXY_IPS` | — | comma-separated CIDRs of the server's own reverse proxy. Default: loopback and private ranges (Coolify's Traefik on the Docker network). See *Visitor IP* below |
| `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` | — | creates the admin once on first start |

Persistent volume: `/app/data` (uploaded images under `/app/data/media`).

## Contact numbers, WhatsApp and call buttons
- **One source.** The public WhatsApp and call numbers live in the admin under **Settings → أرقام التواصل**
  (`ContactNumbers`): `9715` followed by eight digits. Every button, link and shown number reads them there; the
  shown number (`+971 5X XXX XXXX`) is derived from the stored one. «تفعيل زر الواتساب» off hides every WhatsApp
  button. The old `phone`, `phone_display` and `whatsapp` columns of Company details are kept in the database
  but are no longer edited or read.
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
pip install -r requirements.txt
export DEBUG=1 DATABASE_URL=postgres://opal:opal@localhost:5432/opal
python manage.py migrate && python manage.py seed_site && python manage.py runserver
python manage.py test        # every page in both languages, quote form, noindex, sitemap, drafts, import
```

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
