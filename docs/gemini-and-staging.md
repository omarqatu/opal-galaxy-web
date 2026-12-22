# Gemini metadata, and getting staging running

Two things in one place because they are done together: turning on AI-suggested metadata, and the
checks that tell you staging actually works.

---

## Part 1 — Gemini

### What it does, and does not

It looks at a photograph and writes six pieces of text: an English and Arabic title, alt text and
caption, plus a category chosen from the ones Opal already has.

It does **not** look for faces, vehicle plates or personal information. That was deferred, and
nothing in this integration quietly reintroduces it. It does not modify the photograph, and it
does not generate images.

Everything it writes is a **suggestion**. It is shown to a person, it is editable, and only what
that person approves is published.

### It is off by default

`OPAL_AI_PROVIDER` defaults to `mock`, which writes clearly-labelled placeholder text with no
network call and no cost. Placeholder text can never be published — a person has to replace it
first. Staging works fully in this mode, which is why nothing here is blocked on an API key.

The Gemini provider **refuses to be constructed** unless `OPAL_AI_EXTERNAL_PROCESSING=1`. Sending
Opal's photographs to a third party needs Opal's written approval, and a configuration default
must not be able to grant that. The refusal is in the constructor, so no code path reaches a
request without passing it.

### Coolify environment variables

In Coolify, the application's **Environment Variables**:

| Variable | Value | Notes |
|---|---|---|
| `OPAL_AI_PROVIDER` | `gemini` | `mock` until you are ready |
| `OPAL_AI_EXTERNAL_PROCESSING` | `1` | **Only once Opal has approved in writing** |
| `OPAL_AI_MODEL` | e.g. `gemini-3.1-flash-lite` | see below |
| `GEMINI_API_KEY` | the key | mark it **secret** so Coolify hides it |
| `OPAL_AI_TIMEOUT_SECONDS` | `60` | optional |
| `OPAL_AI_ATTEMPTS` | `3` | optional; bounded on purpose |
| `OPAL_AI_MAX_OUTPUT_TOKENS` | `1024` | optional; caps what one call can cost |

The key is read from the environment and never written to the database, never logged, and never
returned by any MCP tool.

### Choosing a model

Prices per million tokens, read from Google's pricing page on **2026-12-22**, as recorded in
`sitemcp/ai.py`:

| Model | Input | Output |
|---|---|---|
| `gemini-2.5-flash-lite` | $0.10 | $0.40 |
| `gemini-3.1-flash-lite` | $0.25 | $1.50 |
| `gemini-3.5-flash-lite` | $0.30 | $2.50 |
| `gemini-3.6-flash`, `gemini-3.8-flash` | $0.75 | $3.75 |
| `gemini-helium` | $1.50 | $7.50 |

A 4000×3000 photograph costs about **1032 input tokens** and the answer is capped at 1024 output,
so on `gemini-3.1-flash-lite` one photograph is roughly **$0.0006**, and a 50-photograph batch
roughly **$0.03**. Start there; a larger model is worth it only if the text is visibly worse.

A model that is not in that table still works — it is simply reported with its token counts and
no cost. Inventing a number would be worse than admitting the price is unknown.

### What it costs, from the database

```bash
python manage.py report_ai_usage
python manage.py report_ai_usage --days 30
python manage.py report_ai_usage --batch <uuid>
```

Per-photograph tokens, calls, time and cost, totalled and broken down by model. **Failed calls are
included**: one that reached Gemini and came back unusable was billed the same, and a report that
counted only successes would understate the bill.

### Timeouts, retries and failures

Every call carries a timeout. A timeout, a rate limit or a server error is retried with a backoff,
at most `OPAL_AI_ATTEMPTS` times. A refusal — bad key, quota, invalid request — is **not** retried:
it would return the same answer every time, at full price each time.

A photograph that cannot be described is marked failed with the reason. The file is untouched, the
batch carries on, and a person can write the text by hand — which makes it publishable exactly as
if the description had succeeded. Nothing about the workflow depends on Gemini being reachable.

### Scheduled processing

```bash
python manage.py process_photo_batches    # every few minutes
python manage.py cleanup_photo_batches    # daily
```

Both are safe to run at any time, alongside the site and alongside each other.

---

## Part 2 — Deployment checklist

**There is no staging environment.** `opalgalaxy.ae` is the live, indexed site, and the
Run workflow button deploys `main` to it. See `docs/staging-readiness.md` §0.

Run these in order after deploying. Each one has an answer you can see.

### Before deploying

- [ ] `SITE_BASE_URL=https://opalgalaxy.ae` — **exact, no trailing slash**. This is the live, indexed site: there is no staging environment, see docs/staging-readiness.md. It is the OAuth
      issuer and the base of the canonical MCP resource. If it does not match what clients reach,
      discovery fails and every token is refused. If it is unset, the server now refuses all
      tokens rather than accepting ones meant for somewhere else.
- [ ] `OPAL_AI_PROVIDER=mock` for the first deployment. Turn Gemini on separately, so that if
      something breaks you know which change did it.
- [ ] `INDEXABLE_HOSTS` unchanged. The live site is indexed; do not alter this.

### After deploying

- [ ] **Migrations applied.** `sitemcp` 0001 to 0004 should be in place; they only add new
      tables and columns, and touch nothing existing.

- [ ] **Discovery answers correctly:**
      ```bash
      curl -s https://opalgalaxy.ae/.well-known/oauth-protected-resource
      curl -s https://opalgalaxy.ae/.well-known/oauth-authorization-server
      ```
      Both must return JSON whose `issuer` and `resource` are the real staging URLs. If `issuer`
      is empty or wrong, fix `SITE_BASE_URL` before going further.

- [ ] **`GET /mcp` is refused with 405**, because this server opens no SSE stream:
      ```bash
      curl -si https://opalgalaxy.ae/mcp | head -3
      ```
      Must be `405`, with `Allow: POST`. A 200 would leave a client waiting for a stream.

- [ ] **An unauthenticated MCP call is refused, and says where to authorise:**
      ```bash
      curl -si -X POST https://opalgalaxy.ae/mcp \
        -H 'Content-Type: application/json' \
        -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | head -20
      ```
      Must be **401**, with a `WWW-Authenticate` header naming the metadata document.

- [ ] **Reachable from Anthropic on port 443.** The server must answer on the standard HTTPS port
      from Anthropic's IP ranges. If Cloudflare is in front, confirm it is not blocking them.
      A URL on any other port is refused by Claude.

- [ ] **A person can upload.** Sign in, Field gallery → Upload batches → start one. The privacy
      notice appears in both languages, the box starts unticked, and nothing uploads until it is
      ticked.

- [ ] **The language switch works** on the upload and review pages, both directions.

- [ ] **Pending photographs are private.** Copy an uploaded photograph's URL, open it in a
      private window: it must not load.

- [ ] **Publication needs a person.** On the review page, "Publish all eligible" shows the
      confirmation screen with counts and reasons before anything happens.

- [ ] **Scheduled commands are set up** (above), and `process_photo_batches` moves a batch from
      *being described* to *waiting for review*.

### Turning Gemini on, afterwards

- [ ] Opal's written approval is on file.
- [ ] Set the variables above, redeploy, and describe **one** batch of two or three photographs.
- [ ] `python manage.py report_ai_usage` shows a cost in the expected range.
- [ ] Read the Arabic. It should be formal MSA, not translated word by word, and it must not name
      a brand, capacity or location. If it does, the prompt needs work before a real batch.

---

## Part 3 — Connecting Claude

1. **Settings → Connectors → Add custom connector.**
2. **URL:** `https://opalgalaxy.ae/mcp` — the endpoint itself, including the path.
3. **Sign-in method:** OAuth.
4. **Client registration:** *Automatic registration (DCR)*. This server supports it, so there is
   nothing to copy by hand.
5. Claude sends you to the site to sign in. **Sign in as the Wagtail account whose permissions you
   want the connector to have** — a token never grants more than the account behind it.
6. The consent page lists what the connector will be able to do and states plainly that it cannot
   publish anything. Approve.

To register a client by hand instead, Claude's redirect URL is exactly
`https://claude.ai/api/mcp/auth_callback`; create an `OAuthClient` with that in `redirect_uris`.

Custom connectors are available on Free, Pro, Max, Team and Enterprise. On Team and Enterprise
only an Owner can add one.

### Then ask Claude

> I want to upload 30 new project photographs to the website gallery.

Claude calls `opal_gallery_create_batch` and gives you an upload link. Open it in a browser while
signed in, confirm the privacy notice, add the photographs. Then ask for the review link, look at
every photograph, and publish the ones that are ready.

**Claude cannot publish.** There is no tool that does. The review page is the only way, and it
needs the "approve field photos" permission.

### Still unconfirmed

The transport claude.ai requires for custom connectors is not documented. This server speaks
Streamable HTTP, which is the current standard and what Claude Code documents for remote servers,
but it has not been tested against a live Claude client. The first connection on staging is the
test. The same applies to ChatGPT, where the plans that allow custom MCP plugins are undocumented.

---

## A note on the OAuth implementation

The authorization server here is hand-written. As of 2026-12-22, `django-oauth-toolkit` 3.4.2
ships the same capabilities built in and states that it supports the MCP authorization-server
role. Migrating to it is worth doing — the case is maintenance, not correctness — but as a
separate task, after staging is running. The comparison, including two places where this
implementation is stricter than the toolkit's defaults, is in `docs/mcp-spec.md`.
