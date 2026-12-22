# Deploying the MCP gallery and Gemini

**Read the first section before anything else. An earlier version of this document was wrong
about where this site is deployed, and the correction changes what you should do.**

---

## 0. There is no staging

Established on 2026-12-22 from the Coolify dashboard and from the live domains:

| Domain | What it actually does |
|---|---|
| **`opalgalaxy.ae`** | **the live site.** HTTP 200, and `<meta name="robots" content="index, follow">` — it is indexed |
| `www.opalgalaxy.ae` | redirects to `opalgalaxy.ae` |
| **`new.opal-galaxy.com`** | **redirects to `opalgalaxy.ae`.** It is not a separate site |
| `opal-galaxy.com` | redirects to `opalgalaxy.ae` |

In Coolify, project *opalgalaxy*, environment named **production**:

| Resource | Type | Domain |
|---|---|---|
| `opal-wagtail` | Application | `www.opalgalaxy.ae` |
| `opal-web` | Application | `opal-galaxy.com` — described as *opal-static-preview* |
| `opalDB` | PostgreSQL 17 | for `opal-wagtail` |

**One Wagtail application. One database. No staging environment, and no staging database.**

GitHub Actions confirms the rest: 39 `workflow_dispatch` runs, every one from `main`, and the
`deploy` job ran and succeeded in each of the recent ones — five times on 22 December alone.
**The Run workflow button deploys `main` to the live, indexed site.** That is, and has been, the
normal rhythm of this project.

### What this document used to say, and why it was wrong

It argued that production could not be affected, citing `CLAUDE.md`: *"The old static site still
serves opal-galaxy.com"*. That is stale. The roles have reversed: the Wagtail site is live on
`opalgalaxy.ae`, and the old static site is the preview.

It then recommended running the workflow **from the branch** `claude/mcp-gemini` with
`deploy: true`. **That recommendation is withdrawn.** It would have put unmerged code on the live
public site.

Every instance of `SITE_BASE_URL=https://new.opal-galaxy.com` in the earlier draft was wrong too.
The correct value is `https://opalgalaxy.ae`.

Documents are not evidence about servers. These facts came from the dashboard and from `curl`.

---

## 1. What changes for a visitor

**Nothing.** Everything added is either behind the Wagtail login or on a new URL:

- new app `sitemcp`, with its own tables — no existing table is altered;
- new admin pages under `/admin/field-gallery/batch/`;
- a new endpoint at `/mcp`, and OAuth metadata under `/.well-known/`;
- migrations `sitemcp` 0001–0005, which **only add** tables and columns.

No public page, template, or URL that exists today is changed. The one existing test that was
touched is `core.test_leads`, and only to narrow a guard so it ignores admin templates.

The Gemini provider stays off: `OPAL_AI_PROVIDER=mock` and `OPAL_AI_EXTERNAL_PROCESSING=0`.

**The one visible consequence:** the acceptance test in §5 publishes photographs to the real
public gallery. Use photographs you own, and withdraw them afterwards.

---

## 2. The order, and why

Deployment follows the project's normal flow, the one `CLAUDE.md` describes and the one those 39
runs used: **review → merge → deploy from `main`.** Not from a branch.

1. **Back up `opalDB`.** Migrations are about to run against the live database. The backup is the
   only step that cannot be taken after it is needed.
2. **Check `SITE_BASE_URL`** on `opal-wagtail`. It must be `https://opalgalaxy.ae`.
3. **Merge PR #43** into `main`.
4. **Deploy:** Actions → Run workflow → branch `main` → deploy `true`.
5. **Verify** (§4).
6. **Then #46** (Gemini), separately, the same way.

Doing #43 and #46 as two deployments rather than one is deliberate: if something is wrong, the
question "which change caused it" should have one answer.

### A note on ordering with PR #47

PR #47 (*Home page brand video section*) also changes
`locale/ar/LC_MESSAGES/django.mo`. That file is **binary**, so git cannot merge it: whichever of
#47 and #43 lands in `main` second will conflict, and **a conflicted pull request runs no CI at
all** — it shows nothing rather than failing. Whichever order you choose, the second one needs
`main` merged into it and the `.mo` regenerated from the merged `.po`. That takes a few minutes
and has been done once already.

---

## 3. Environment variables

On `opal-wagtail`, before deploying.

### Must be set

```
SITE_BASE_URL=https://opalgalaxy.ae
OPAL_AI_PROVIDER=mock
OPAL_AI_EXTERNAL_PROCESSING=0
```

`SITE_BASE_URL` already exists for the admin links and the click log. It now also serves as the
**OAuth issuer** and the base of the MCP resource `https://opalgalaxy.ae/mcp`. It must be exact,
with **no trailing slash**: if it does not match what clients reach, OAuth discovery fails, and
if it is unset the server refuses every token rather than accepting one meant for elsewhere.

### Leave unset

`GEMINI_API_KEY`, `OPAL_AI_MODEL`, `OPAL_AI_TIMEOUT_SECONDS`, `OPAL_AI_ATTEMPTS`,
`OPAL_AI_MAX_OUTPUT_TOKENS`. Nothing reaches Google while the provider is `mock`, and the Gemini
provider refuses to be constructed while external processing is off, whatever else is set.

**No secrets are needed to deploy, and none appear in this document.**

### Migrations

Nothing to run by hand: `entrypoint.sh` runs `migrate --noinput` on every container start, before
gunicorn. To confirm afterwards, in Coolify → `opal-wagtail` → **Terminal**:

```bash
python manage.py showmigrations sitemcp
```

All five should be `[X]`.

### Scheduled tasks

Alongside the existing `resend_unnotified_leads`:

| Command | Schedule |
|---|---|
| `python manage.py process_photo_batches` | `*/5 * * * *` |
| `python manage.py cleanup_photo_batches` | `30 2 * * *` |

Both are safe to run at any time, alongside the site and each other.

---

## 4. Verification after deploying

```bash
curl -s https://opalgalaxy.ae/health
```
The existing check. If this fails, stop and roll back before looking at anything else.

```bash
curl -s https://opalgalaxy.ae/
```
The public home page must be unchanged. This is the one that matters most: visitors come first.

```bash
curl -s https://opalgalaxy.ae/.well-known/oauth-protected-resource
```
`resource` must be `https://opalgalaxy.ae/mcp`, `authorization_servers` must be
`["https://opalgalaxy.ae"]`. If `issuer` is empty, `SITE_BASE_URL` is unset — fix it and redeploy.

```bash
curl -si https://opalgalaxy.ae/mcp | head -3
```
Must be **405** with `Allow: POST`. This server opens no SSE stream, and a 200 would leave a
client waiting for one.

```bash
curl -si -X POST https://opalgalaxy.ae/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | head -20
```
Must be **401** with a `WWW-Authenticate` header naming the metadata document. A 200 here would
mean the endpoint is open, which it must never be.

Then open `https://opalgalaxy.ae/admin/` and confirm **Upload batches** is in the menu.

### If something is wrong

Redeploy the previous image from Coolify → `opal-wagtail` → **Deployments**, which lists earlier
deployments and can roll back to one. The new tables stay behind; they are unused by the old code
and harm nothing.

---

## 5. The acceptance test — on the live site

Three photographs **you own**. Not Opal project photographs.

1. Ask Claude: *"I want to upload three test photographs to the website gallery."*
2. Open the upload URL, signed in. Confirm the privacy notice appears in both languages and that
   nothing uploads until the box is ticked.
3. Upload the three.
4. Wait for `process_photo_batches`, or run it once from the Coolify terminal.
5. On the review page, confirm each shows **"Simulated text"** and **"Cannot be published yet"**.
6. Write real bilingual metadata by hand for all three. The blockers should clear.
7. Publish two. The confirmation screen must show **2 will be published** and the third excluded
   with its reason.
8. Reject the third.

Then check:

| Check | Where | Expected |
|---|---|---|
| The two are public | `https://opalgalaxy.ae/gallery/` and `/ar/gallery/` | both, with your text |
| The rejected one is not | the same pages | absent |
| It is still private | its URL from the review page, in a private window | does not load |
| Batch status over MCP | ask Claude | 2 approved, 1 rejected |
| No AI was used | `python manage.py report_ai_usage` | *"No AI calls recorded"* |

The audit record:

```bash
python manage.py shell -c "
from sitemcp.models import PublicationRecord
for r in PublicationRecord.objects.all()[:5]:
    print(r.original_name, '|', r.approved_by_username, '|', r.approved_at,
          '| notice', r.privacy_notice_version,
          '| confirmed by', r.privacy_confirmed_by_username)
"
```

**Afterwards, withdraw the two test photographs** in the Field gallery admin: untick *Approved for
publication*. They leave the site immediately; the record of their publication is kept, which is
the point of keeping it.

---

## 6. Connecting Claude

1. **Settings → Connectors → Add custom connector.**
2. **URL:** `https://opalgalaxy.ae/mcp`
3. **Sign-in method:** OAuth. **Client registration:** *Automatic registration (DCR)*.
4. Sign in as the Wagtail account whose permissions the connector should have.
5. Approve on the consent page.

The account needs: `core.add_fieldphoto`, `core.change_fieldphoto`, Wagtail *Images → Add* on a
collection, and `wagtailadmin.access_admin`. Add `core.approve_fieldphoto` only for an account
that should be able to publish.

Then ask Claude to list its tools: there should be exactly seven, all starting `opal_gallery_`.

Diagnosis, if it fails: run the four `curl` commands in §4 first. They separate "the server is
wrong" from "Claude's end is wrong" in under a minute.

**Still untested:** no real Claude or ChatGPT client has connected to this server. The transport
claude.ai requires for custom connectors is undocumented. The first connection is the test.
