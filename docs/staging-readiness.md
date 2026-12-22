# Staging readiness: the MCP gallery and Gemini

What is confirmed, what is not, and the exact steps. Written to be read before deploying, not
after.

---

## 1. What the deployment actually does

Read from `.github/workflows/deploy.yml`, `Dockerfile`, `entrypoint.sh` and `README.md` in this
repository. Nothing here is inferred from outside them.

### The warning is correct, and worth restating

```yaml
build:
  needs: test
  if: github.event_name == 'workflow_dispatch'      # <- not "and inputs.deploy"
```

**`build` runs on every `workflow_dispatch`, whatever `deploy` is set to**, and pushes:

```
ghcr.io/omarqatu/opal-galaxy-web:latest
ghcr.io/omarqatu/opal-galaxy-web:<commit sha>
```

So `deploy: false` does **not** mean "nothing changes". It means "the webhook is not called". The
`:latest` tag is overwritten either way, and anything configured to pull `:latest` will pick the
new image up at its next restart — whenever that happens, for whatever reason.

Treat `deploy: false` as *deferred*, not *isolated*.

### What is shared, and what is not

| | Finding | Basis |
|---|---|---|
| **Docker image tags** | One image repository, one `:latest`, one webhook. Whether anything other than staging consumes them is **UNCONFIRMED**. | `deploy.yml` |
| **Coolify webhook** | One secret, `COOLIFY_WEBHOOK`, one step named *Trigger Coolify deploy (opal-wagtail)*. One target. | `deploy.yml`; `README.md` §Deploy |
| **Database** | One `DATABASE_URL` per Coolify application. This application has one deployment, which is staging. | `README.md` env table |
| **Media storage** | Persistent volume `/app/data`, media under `/app/data/media`. Per application. | `Dockerfile` (`VOLUME ["/app/data"]`), `README.md` |
| **Environment variables** | Set on the Coolify application. One application, one set. | `README.md` |

### Production isolation: UNCONFIRMED

An earlier draft of this document argued that production could not be affected, because
`CLAUDE.md` says *"The old static site still serves opal-galaxy.com"*. **That argument does not
hold, and the claim is withdrawn.**

The repository disagrees with itself about which domain is which:

| Source | Says |
|---|---|
| `opal/settings.py` | `CANONICAL_BASE_URL` defaults to **`https://opalgalaxy.ae`** |
| `README.md` §Quote form | production Turnstile widget for domain **`opal-galaxy.com`** |
| `CLAUDE.md` | the old static site serves **`opal-galaxy.com`** |
| `status.md` | the main-domain switch is still outstanding |

`review/mcp-phase0-report.md` (D3) already recorded this as a pending decision. Two different
domains appear as "the real one" depending on which file you read, and a document is not evidence
about a server in any case: what a Markdown file believes about hosting has no bearing on what
Coolify is actually configured to do.

**So production isolation is UNCONFIRMED.** Treat the deployment as capable of affecting anything
that consumes `ghcr.io/omarqatu/opal-galaxy-web:latest`, until the Coolify dashboard says
otherwise. The checks below are what settle it.

### UNCONFIRMED — cannot be inspected from the repository

- **The value and target of `COOLIFY_WEBHOOK`.** It is a repository secret. I cannot read it and
  did not try. That it is named `opal-wagtail` is a step label, not proof of its target.
- **Whether Coolify auto-pulls `:latest`.** Coolify can watch a registry tag. If the staging
  application is configured that way, a build with `deploy: false` still changes staging at its
  next restart. **Please check this in Coolify before relying on `deploy: false` for anything.**
- **Whether any second Coolify application pulls the same image.** Nothing in the repository
  suggests one, but absence from a repository is not absence from a server.
- **Whether a separate production Coolify application exists for this Wagtail project**, ready for
  the eventual domain switch. Not visible here.
- **The staging database's size, backups, or whether a snapshot exists.** Not visible here.

I have not invented values for any of these. Each needs a look at the Coolify dashboard.

### The safest existing method

There is no "build without consequences" path, so do not look for one: `deploy: false` still
overwrites `:latest`. The route is the deliberate one, **once three things have been checked in
Coolify** — not before.

**Check first:**

1. **Which application does `COOLIFY_WEBHOOK` target?** It must be the staging application
   serving `new.opal-galaxy.com`.
2. **Does any other application pull `ghcr.io/omarqatu/opal-galaxy-web`?** If one does, pushing
   `:latest` reaches it at its next restart whatever `deploy` is set to.
3. **Does the staging application auto-pull `:latest`, or deploy only on the webhook?** This
   decides whether `deploy: false` means anything at all here.

If 2 finds a second consumer, **stop**: the right fix is to pin that application to a specific
`:<sha>` tag, or to give this branch its own tag, before any build runs. That is a change to the
deployment workflow, which is outside what I may do and outside what this document recommends.

**Then, and only then:**

> **GitHub → Actions → "Opal Galaxy (Wagtail) — Test, Build & Deploy" → Run workflow**
> **Branch: `claude/mcp-gemini`** · **Deploy to Coolify after build: `true`**

`deploy: true` is *safer* than `deploy: false` once check 2 is clear, because it makes the change
happen now and visibly rather than leaving a new `:latest` in the registry to be picked up later
by a restart nobody connects to this change.

The `test` job runs first and `build` only happens if it passes, so a broken branch cannot
produce an image.

---

## 2. First deployment configuration

Set these on the Coolify application **before** deploying.

### Required, new

```
SITE_BASE_URL=https://new.opal-galaxy.com
OPAL_AI_PROVIDER=mock
OPAL_AI_EXTERNAL_PROCESSING=0
```

`SITE_BASE_URL` is already required by the existing site (admin links, the click log's
same-origin check). It now also serves as the **OAuth issuer** and the base of the MCP canonical
resource `https://new.opal-galaxy.com/mcp`.

It must be exact, with **no trailing slash**. If it does not match what clients reach, OAuth
discovery fails. If it is unset, the server refuses every token rather than accepting one meant
for somewhere else.

### Already required by the existing site

Unchanged by this work, listed so nothing is dropped when editing the variable list:
`SECRET_KEY`, `DATABASE_URL`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `TURNSTILE_SITE_KEY`,
`TURNSTILE_SECRET_KEY`, `INDEXABLE_HOSTS` (leave as it is — staging stays `noindex`),
`CANONICAL_BASE_URL`, `N8N_LEAD_WEBHOOK_URL`, `N8N_WEBHOOK_SECRET`.

### Not yet — Gemini

Leave unset for the first deployment:
`GEMINI_API_KEY`, `OPAL_AI_MODEL`, `OPAL_AI_TIMEOUT_SECONDS`, `OPAL_AI_ATTEMPTS`,
`OPAL_AI_MAX_OUTPUT_TOKENS`.

With `OPAL_AI_PROVIDER=mock` nothing reaches Google, and the Gemini provider refuses to be
constructed while `OPAL_AI_EXTERNAL_PROCESSING=0` whatever else is set.

**No secrets appear in this document, and none are needed to deploy.**

### Migrations

**Nothing to run by hand.** `entrypoint.sh` runs `python manage.py migrate --noinput` on every
container start, before gunicorn. The new migrations are `sitemcp` 0001–0005; they add new tables
and columns only and touch nothing existing.

To confirm afterwards, in Coolify → the application → **Terminal**:

```bash
python manage.py showmigrations sitemcp
```

All five should be `[X]`.

### Scheduled tasks

In Coolify → the application → **Scheduled Tasks**, alongside the existing
`resend_unnotified_leads`:

| Command | Schedule | What it does |
|---|---|---|
| `python manage.py process_photo_batches` | `*/5 * * * *` | Describes uploaded photographs |
| `python manage.py cleanup_photo_batches` | `30 2 * * *` | Retention: expired uploads and reviewed originals |

Both are safe to run at any time, alongside the site and each other. If Coolify's field rejects
`CRON_TZ=`, these are already in UTC and need no prefix.

### Verification, in order

```bash
curl -s https://new.opal-galaxy.com/.well-known/oauth-protected-resource
```
`resource` must be `https://new.opal-galaxy.com/mcp` and `authorization_servers` must be
`["https://new.opal-galaxy.com"]`. If `issuer` is empty, `SITE_BASE_URL` is unset — stop and fix
it.

```bash
curl -s https://new.opal-galaxy.com/.well-known/oauth-authorization-server
```
`issuer` must be identical to the URL it was fetched from.

```bash
curl -si -X POST https://new.opal-galaxy.com/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | head -20
```
Must be **401**, with `WWW-Authenticate: Bearer resource_metadata="…"`. A 200 here would mean the
endpoint is unauthenticated, which it must never be.

```bash
curl -s -X POST https://new.opal-galaxy.com/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize"}'
```
Must be **200** — a client has to be able to see what this is before it has anything to
authenticate with.

```bash
curl -s https://new.opal-galaxy.com/health
```
Existing check, must still pass.

Then open `https://new.opal-galaxy.com/admin/` and confirm **Upload batches** appears in the menu.

---

## 3. Connecting Claude

### Permissions first

The account you sign in as is the account the connector gets. Create or confirm a Wagtail group
with:

| Permission | Needed for |
|---|---|
| `core | field photo | Can add field photo` | creating batches, uploading |
| `core | field photo | Can change field photo` | editing metadata |
| `core | field photo | Can approve field photos for publication` | **publishing** |
| Wagtail **Images → Add** on a collection | creating the image on approval |
| `wagtailadmin | admin | Can access Wagtail admin` | reaching any of the pages |

Without the approve permission the connector can do everything except publish — which is a
reasonable way to try it first.

### Adding the connector

1. **Settings → Connectors → Add custom connector.**
2. **URL:** `https://new.opal-galaxy.com/mcp` — the endpoint itself, including `/mcp`.
3. **Sign-in method:** OAuth.
4. **Client registration:** *Automatic registration (DCR)*. This server supports it.
5. Claude sends you to the site. **Sign in as the account chosen above.**
6. The consent page lists the scopes, what the account can do, and states that the connector
   cannot publish anything. Approve.

To register a client by hand instead, Claude's redirect URL is exactly
`https://claude.ai/api/mcp/auth_callback`.

### Confirming all seven tools

Ask Claude:

> List the tools you have from the Opal Galaxy connector.

Expect exactly these seven:

```
opal_gallery_create_batch      opal_gallery_batch_status
opal_gallery_list_items        opal_gallery_update_metadata
opal_gallery_review            opal_gallery_cancel_batch
opal_gallery_categories
```

Then:

> Use opal_gallery_categories to list the gallery categories.

It should return the real categories from the admin. If it returns an empty list, create one in
Wagtail first — the metadata rules forbid inventing categories.

### Diagnosing a failed connection

| Symptom | Likely cause | Check |
|---|---|---|
| Claude cannot reach the server | not reachable from Anthropic's cloud on port **443** | `curl` the metadata URL from outside; check Cloudflare is not blocking Anthropic's ranges |
| "Could not discover authorization" | `SITE_BASE_URL` wrong or unset | the first `curl` above: `issuer` must match the URL exactly |
| Consent page 404 | app not deployed, or the admin URL changed | open `/admin/mcp/authorize/` while signed in |
| Authorised, then every tool call fails | token audience mismatch — `SITE_BASE_URL` changed after the token was issued | re-check the metadata, then disconnect and reconnect the connector |
| `invalid_token` on every call | token expired (one hour) and refresh failed | reconnect; check the server clock |
| Tools listed but all return "cannot upload" | the signed-in account lacks gallery permissions | the permission table above |
| Connector added but no tools | `initialize` reachable, `tools/list` refused | the 401 `curl` above should name the metadata document |

A useful first move for any of these: run the four `curl` commands in §2. They separate "the
server is wrong" from "Claude's end is wrong" in under a minute.

---

## 4. First end-to-end acceptance test

**Use three non-client test photographs.** Not Opal's project photographs — anything clearly
non-client, such as generic equipment photographs you own or synthetic images. The point is to
exercise the path, and the path ends in publishing to a real gallery.

### Steps

1. **Ask Claude:**
   > I want to upload three test photographs to the website gallery.

   It calls `opal_gallery_create_batch` and returns an upload URL. **Record the batch id.**

2. **Open the upload URL** in a browser, signed in. Confirm:
   - the privacy notice appears in **both** languages;
   - the confirmation box starts **unticked**;
   - nothing can be uploaded until it is ticked.

3. **Upload the three photographs.** Each shows its own progress and can fail on its own.

4. **Wait for `process_photo_batches`** (up to 5 minutes), or run it once from the Coolify
   terminal. With the mock provider each photograph gets clearly-labelled placeholder text and
   **no category**.

5. **Open the review page** (ask Claude for the link, or follow it from the upload page).
   Confirm each photograph shows **"Simulated text, not a description of this photograph"** and
   **"Cannot be published yet"** listing the placeholder fields.

6. **Write real bilingual metadata by hand** for all three: English and Arabic title, English and
   Arabic alt text. Captions optional. Save. The blockers should disappear.

   This is the manual fallback working: no Gemini involved at any point.

7. **Select two → Publish selected.** The confirmation screen must show:
   - **2 photographs will be published**;
   - the third as excluded, with its reason — or not listed, if you did not select it.

   Confirm.

8. **Select the third → Reject selected.**

### What to verify afterwards

| Check | Where | Expected |
|---|---|---|
| The two appear in the gallery | `https://new.opal-galaxy.com/gallery/` and `/ar/gallery/` | both, with the English and Arabic text you wrote |
| The rejected one is **not** public | the same pages, and search | absent |
| The rejected one is **still private** | copy its URL from the review page, open in a private window | must **not** load |
| Batch status through MCP | ask Claude: *"What is the status of batch `<id>`?"* | `counts` showing 2 approved, 1 rejected |
| The audit record | Coolify terminal (below) | one record per published photograph |

```bash
python manage.py shell -c "
from sitemcp.models import PublicationRecord
for r in PublicationRecord.objects.all()[:5]:
    print(r.original_name, '|', r.approved_by_username, '|', r.approved_at,
          '| notice', r.privacy_notice_version,
          '| confirmed by', r.privacy_confirmed_by_username)
"
```

Each line should name **who approved it**, **when**, **which privacy notice version** was in
force, and **who confirmed that notice** — which may be a different person, and that is the point
of recording both.

Then:

```bash
python manage.py report_ai_usage
```

With the mock provider: *"No AI calls recorded"*. Anything else means something reached a paid
provider, and should be investigated before going further.

### If the test passes

Staging works end to end with no AI involved at all. Turning Gemini on afterwards is a separate,
reversible change — `docs/gemini-and-staging.md` covers it.

---

## 5. What still needs your approval

1. **Confirm in Coolify**, before anything is built: which application the webhook targets,
   whether any other application pulls this image, and whether staging auto-pulls `:latest`.
   These are the checks that make the deployment safe, and they are the ones I cannot do.
   Production isolation is **UNCONFIRMED** until they are done — the repository's own files
   disagree about which domain is the live one.
2. **Run the workflow** from `claude/mcp-gemini` with `deploy: true`.
3. **Set the three variables** in §2 before that run.
4. **Add the two scheduled tasks.**

Nothing in this document deploys anything, and nothing here should be run by a session. The
deployment is yours, from GitHub, as the project rules require.
