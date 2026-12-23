# Opal Galaxy Site MCP v1

A remote MCP server built into the Wagtail site. It lets someone ask Claude or ChatGPT to start a
photograph upload for the field gallery, then hands them a link to do the parts that need a person:
confirming the privacy notice, and approving what gets published.

Endpoint: `https://new.opal-galaxy.com/mcp`.

**Phase 2** added two capabilities the first design deliberately withheld: a client can *look at* a
private photograph, and a client can *publish* one. Both are off by default, each behind its own
environment flag, and the browser review page keeps working regardless of either. Phase 1's
sentence "there is no tool that publishes" was a product decision, not a security property; the
product decision changed, so the safeguards were built rather than the wording loosened.

## What it is, in one paragraph

JSON-RPC 2.0 over Streamable HTTP, authenticated with OAuth 2.1. Every method answers immediately
with a single JSON object, so it runs as an ordinary Django view on the gunicorn workers the site
already has: no SSE stream, no event loop, no Redis, no Celery, no extra service.

Because there is no stream, **`GET /mcp` answers `405 Method Not Allowed`** with `Allow: POST`.
Streamable HTTP makes the GET stream optional and requires exactly that of a server which does
not open one. It matters beyond conformance: a client that gets 200 from GET reasonably concludes
a stream exists and waits for events that never arrive. The 405 body still names the transport
and the metadata document, so a person who curls it is not left guessing.

The OAuth discovery endpoints are separate URLs and keep answering GET — a client cannot
authorise without them.

## Authorization

The site is both the OAuth **resource server** and the **authorization server**, which the MCP
specification allows. The accounts are the Wagtail accounts and the permissions are the Django
permissions, so there is no second copy of either. A token never grants more than the account
behind it already had.

| Thing | Where |
|---|---|
| Protected Resource Metadata (RFC 9728) | `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp` |
| Authorization Server Metadata (RFC 8414) | `/.well-known/oauth-authorization-server` |
| Authorization (consent page) | `/admin/mcp/authorize/` |
| Token | `/mcp/token/` |
| Dynamic client registration (RFC 7591) | `/mcp/register/` |
| Revocation (RFC 7009) | `/mcp/revoke/` |

* **PKCE with S256 is required.** `plain` is not offered.
* **Resource Indicators (RFC 8707).** A token records the server it was issued for, and a token
  whose audience is not this server is refused on every request — even one we issued ourselves.
  This is the check that stops a token for another MCP server working here.
* **401** carries `WWW-Authenticate: Bearer resource_metadata="…"`, which is how a client finds
  the metadata document in the first place.
* Access tokens last an hour. Refresh tokens last 30 days and **rotate**: using one retires it.
* Tokens are stored hashed, so a leaked database row is not a working credential.
* There are **no permanent shared access tokens**.

### Scopes

| Scope | Granted | What it allows |
|---|---|---|
| `gallery:read` | by default | See batches and photographs, and previews |
| `gallery:write` | by default | Create batches, edit text and publication settings |
| `gallery:publish` | **only by ticking a box on the consent page** | Prepare and execute a publication |
| `offline_access` | on request | Refresh tokens |

`offline_access` is understood but deliberately not listed in the resource's `scopes_supported`,
as the specification advises. `gallery:publish` **is** listed, because a client has to be able to
discover it.

`gallery:publish` is never part of a default grant. The authorization endpoint strips it from
whatever a client asks for and puts it back only if the person ticks the publication box on the
consent page — a box that appears only when `OPAL_MCP_PUBLICATION_ENABLED` is on **and** the
signed-in account holds `core.approve_fieldphoto`. A refresh can narrow a token's scope and never
widen it, and no scope is ever added to a token after it is issued, so **every token issued before
phase 2 is incapable of publishing and stays that way**. Granting it means a fresh authorization:
remove the connector in Claude, add it again, and tick the box.

## The tools

Twelve. Seven from phase 1, four from phase 2, and one experimental.

| Tool | Scope | Read-only | Flag |
|---|---|---|---|
| `opal_gallery_create_batch` | `gallery:write` | no | |
| `opal_gallery_batch_status` | `gallery:read` | yes | |
| `opal_gallery_list_items` | `gallery:read` | yes | |
| `opal_gallery_update_metadata` | `gallery:write` | no | |
| `opal_gallery_bulk_update_metadata` | `gallery:write` | no | |
| `opal_gallery_get_preview` | `gallery:read` | yes | `OPAL_MCP_IMAGE_PREVIEW_ENABLED` |
| `opal_gallery_upload_attachment` | `gallery:write` | no | `OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED` |
| `opal_gallery_prepare_publication` | `gallery:publish` | no | `OPAL_MCP_PUBLICATION_ENABLED` |
| `opal_gallery_publish` | `gallery:publish` | no | `OPAL_MCP_PUBLICATION_ENABLED` |
| `opal_gallery_review` | `gallery:read` | yes | |
| `opal_gallery_cancel_batch` | `gallery:write` | no | |
| `opal_gallery_categories` | `gallery:read` | yes | |

Read-only tools carry `readOnlyHint`. ChatGPT treats a tool **without** that hint as a write and
asks the person before each call, which is the behaviour we want for the ones that are not.
`opal_gallery_publish` carries `readOnlyHint: false` and `openWorldHint: true`, because its effect
is on the public website rather than on this server's own bookkeeping; `destructiveHint: false`,
because publishing adds and a photograph can be withdrawn in the admin; and `idempotentHint: true`,
because a repeated call with the same request id replays the first outcome instead of publishing
again.

`tools/list` shows a token only the tools its scopes could call, so a connector authorised before
phase 2 sees the nine it has always seen.

### `opal_gallery_get_preview`

A downscaled, re-encoded JPEG of one photograph waiting in a private batch, returned as MCP image
content so the assistant can write the text itself without a Gemini call. Gemini stays available
as an optional background provider and is unaffected.

* Longest edge 1280 px by default (`small` 512, `medium` 896, `large` 1280). Nothing else is
  offered, so no caller can ask for the original back by naming a big enough number.
* Rebuilt from the pixels into a blank image, so EXIF, GPS, maker notes and colour profiles have
  no route through it even if a stored file somehow carried them.
* Quality steps down until the encoded preview is under 1.2 MB.
* No URL, no cache, no temporary file. The bytes go back in the JSON-RPC response and nowhere else,
  and are never logged.
* **Gated.** Handing an unpublished photograph of a customer's premises to an MCP client is
  external processing by any honest reading, whichever client it is. It has its own flag rather
  than sharing `OPAL_AI_EXTERNAL_PROCESSING`, because Opal may want one and not the other.

### `opal_gallery_upload_attachment` (experimental)

Takes a photograph the person attached to the conversation, using OpenAI's documented
`_meta["openai/fileParams"]`, and puts it in a private batch through the existing upload path.
Hidden unless its flag is on, and refuses every URL unless its host is listed in
`OPAL_MCP_ATTACHMENT_HOSTS`, which is empty by default. The batch's privacy confirmation must
already have been given by a person in a browser; the tool refuses with the link and never gives
it. Claude cannot use this: it transfers files only for connectors listed in its own directory.
The whole question, the evidence and the acceptance procedure are in
`docs/mcp-direct-attachments.md`.

### Publishing: two tools, on purpose

`opal_gallery_prepare_publication` validates a selection against the existing eligibility service,
writes down exactly what it includes, and publishes nothing. `opal_gallery_publish` takes that one
request id and a confirmation reference, and can name nothing the preparation did not already list.

A single tool taking a list of photographs and an `approved: true` flag would be a tool where the
argument doing the authorising is written by the same model that chose the photographs. **A
standalone `approved=true` can never publish anything here, because `opal_gallery_publish` has no
argument that could say what to publish.**

A prepared request is bound to, and refused if any of these has moved:

* the exact item ids;
* each file's SHA-256, so swapping the bytes behind identical text is caught;
* each photograph's fingerprint — status, category, all six text fields, and all four publication
  settings;
* the batch's privacy notice version.

It lives ten minutes (`OPAL_MCP_PUBLICATION_REQUEST_MINUTES`), is claimed under a row lock so two
simultaneous calls cannot both win, is single use, and a retry replays the stored outcome rather
than republishing. Partial failure is reported per photograph; the ones that succeeded are not
re-published by a later retry.

What the server enforces for itself, every time:

1. a valid OAuth identity and an unexpired, audience-bound token;
2. the `gallery:publish` scope;
3. `core.approve_fieldphoto` on the account — **re-checked at publish, not only at prepare**, so a
   permission withdrawn in between stops the publication;
4. `OPAL_MCP_PUBLICATION_ENABLED`;
5. the request belongs to the calling user, is unexpired and unused;
6. every binding above still matches;
7. the batch's privacy acknowledgement exists;
8. the existing publication eligibility rules: READY only, both languages complete, real Arabic in
   the Arabic fields, no unchanged placeholder, the file still in private storage, not already
   published, and not an identical file published from another batch.

### What the server can and cannot attest to

**Enforced by this server:** everything in the list above.

**Not enforced by this server, and depending entirely on the client and the assistant:** that a
person was asked, understood the summary, and said yes. The server receives a tool invocation
generated by a model. It does not receive a person.

So the audit record says `approval_mechanism = mcp_client_mediated_confirmation` and
`independently_verified_approval = false` for every MCP publication, and the publish response
repeats it in words. Browser publications record
`approval_mechanism = browser_confirmation_page_signed_in` and `true`, because a signed-in person
clicking Publish on a confirmation screen is the strongest evidence this system collects.

Where a client supports per-call approval — Claude asks before each write tool unless the person
has chosen otherwise for that tool — that is the confirmation in practice. It is the client's
behaviour, not ours. OTP, passkeys and MCP Apps were deferred to a later phase.

### Publishing: what the assistant is asked to do

The tool descriptions and the server instructions tell it to read the preparation summary back to
the person, ask plainly whether to publish, and call `opal_gallery_publish` only after a clear yes
— and that praise, thanks, silence or a vague reply is not an answer to that question. This is
guidance to a model and is not a control. The controls are the eight items above.

## What a person does

```
"I want to upload 30 photographs to the website gallery."
        |
        v
opal_gallery_create_batch  ->  upload URL (expires in 24 hours)
        |
        v
The person opens it, signed in. Reads the bilingual privacy notice. Ticks the box.
Drags in photographs; each one uploads on its own and can be retried on its own.
        |
        v
process_photo_batches (scheduled) suggests bilingual metadata
        |
        v
opal_gallery_list_items / opal_gallery_update_metadata  ->  edit the suggestions
        |
        v
opal_gallery_review  ->  review URL
        |
        v
The person looks at each photograph and approves. Only then does it reach the gallery.
```

## Connecting Claude

1. Settings → Connectors → **Add custom connector**.
2. URL: `https://new.opal-galaxy.com/mcp` — the endpoint itself, with the path.
3. Sign-in method: **OAuth**. Client registration: **Automatic registration (DCR)**, which this
   server supports.
4. Sign in with the Wagtail account that should be used, and approve on the consent page.

If you would rather register a client by hand, Claude's redirect URL is
`https://claude.ai/api/mcp/auth_callback` — create the `OAuthClient` with exactly that in
`redirect_uris`.

Custom connectors are available on Free, Pro, Max, Team and Enterprise. On Team and Enterprise only
an Owner can add one. The server must be reachable from Anthropic's cloud on **port 443**; a URL
with any other port is refused.

**Unconfirmed until tested on staging:** claude.ai does not document which transport it requires
for custom connectors. This server speaks Streamable HTTP, which is the current standard and what
Claude Code documents for remote servers, but the claude.ai behaviour has not been verified against
the live staging site. Limits on tool count, response size and timeouts are undocumented too.

## Connecting ChatGPT

1. `chatgpt.com` → Plugins → **Add custom MCP server**.
2. Same URL, authentication **OAuth**.
3. Install the plugin before using it.

ChatGPT supports CIMD and can use DCR when configured. **`search` and `fetch` are no longer
required** for a custom MCP server — that requirement now applies to deep research and company
knowledge, not to custom plugins — so the tools above need no compatibility shim.

Write actions require the person's confirmation in each conversation.

**Unconfirmed:** which ChatGPT plans allow custom MCP plugins, whether workspace admin settings
gate it, and ChatGPT's OAuth redirect URL. None of that is documented on the pages checked, so
registration should use DCR rather than a hand-registered client.

## Configuration

```bash
SITE_BASE_URL=https://new.opal-galaxy.com   # the OAuth issuer; must be exact, no trailing slash

OPAL_MCP_IMAGE_PREVIEW_ENABLED=0            # let MCP clients see private photographs
OPAL_MCP_PUBLICATION_ENABLED=0              # let MCP clients publish
OPAL_MCP_PUBLICATION_REQUEST_MINUTES=10     # how long a prepared publication stays usable

OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=0        # experimental: accept a chat attachment (ChatGPT)
OPAL_MCP_ATTACHMENT_HOSTS=                  # exact hosts a download URL may be on; empty = none
```

Both flags default to **0**. Set them in Coolify under the application's **Environment Variables**
and redeploy; they are read at request time, so no migration or data change is involved in turning
either on or off. Turning `OPAL_MCP_PUBLICATION_ENABLED` back to 0 stops new publications at once
and leaves published photographs, audit records and the browser workflow exactly as they are.

`SITE_BASE_URL` is the issuer identifier **and** the base of the canonical resource
`https://new.opal-galaxy.com/mcp`. It must match what clients reach, exactly, or discovery fails:
the `issuer` in the metadata has to be identical to the URL the metadata was fetched from.

For the AI metadata settings, see `docs/photo-batches.md` and `.env.example`.

## Scheduled commands

```bash
python manage.py process_photo_batches    # suggest metadata; every few minutes
python manage.py cleanup_photo_batches    # retention; daily
```

Both are safe to run at any time, alongside the site and alongside each other.

## Which commit is running

The image carries the commit it was built from, and the server reports the first seven characters
of it. One command, no sign-in, no guessing:

```bash
curl -s https://opalgalaxy.ae/mcp | python3 -c 'import json,sys; print(json.load(sys.stdin)["build"])'
```

It also appears in the version the handshake returns, as semantic versioning's build metadata:

```bash
curl -s -X POST https://opalgalaxy.ae/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["serverInfo"]["version"])'
# 2.0.0+7506d30
```

Compare it with `git log --oneline origin/main -1`. If they differ, the deploy has not landed,
whatever GitHub says — the `deploy` job only asks Coolify to deploy and returns, so a green job
means the request was accepted, not that the image is serving.

An empty `build` means the code is running from a checkout rather than from a built image.
Neither response is cached: both carry `Cache-Control: no-store`.

Seven characters of a commit hash and nothing else. Not the branch, not the build time, not a
path, not a hostname.

## Staging verification

After deploying, check in order:

```bash
curl -s https://new.opal-galaxy.com/.well-known/oauth-protected-resource
curl -s https://new.opal-galaxy.com/.well-known/oauth-authorization-server
curl -si -X POST https://new.opal-galaxy.com/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | head -20
```

The first two must return JSON whose `issuer` and `resource` are the real staging URLs. The third
must return **401** with a `WWW-Authenticate` header naming the metadata document. Then add the
connector in Claude and confirm that the consent page appears and that `opal_gallery_categories`
returns the real categories.

## Wagtail group permissions

Nothing is granted automatically. Two groups, created in **Settings → Groups**, each with
`wagtailadmin.access_admin` and **Images: Add on the *Field gallery* collection**:

| Group | Django permissions | Can do |
|---|---|---|
| Gallery Editor | `core.add_fieldphoto` | Create batches, upload, preview, edit text and settings. Cannot publish, and cannot touch photographs already on the site. |
| Gallery Publisher | the above plus `core.change_fieldphoto`, `core.approve_fieldphoto` | Everything, including publishing and maintaining the live gallery |

`core.change_fieldphoto` is deliberately **not** in the editor role: it is permission to edit
photographs that are already published, which is not an editor's job, and withholding it means
there is no edit form for them to reach rather than a form with a field hidden.

Every tool requires one of these two roles — including the read-only ones. Permissions are checked
on each call against the account as it is then, so removing one takes effect immediately rather
than at token expiry, and a refresh token will not mint a new token for an account that has lost
them.

An editor never gains the ability to publish whatever scope its token carries: the scope, the
Wagtail permission and the site flag are all required, and the permission is re-checked at the
moment of publication, not only when the publication was prepared.

**Images: Add must be on the Field gallery collection** (or an ancestor of it, since Wagtail
inherits collection permissions downwards). Permission to add images to some other collection is
not permission to add field photographs: a published one always lands in that collection.

### Revoking a person's connections

**MCP connections** in the admin menu lists every account with a live connection and cuts all of
its access and refresh tokens at once, without touching the account. It needs
`sitemcp.revoke_mcp_tokens` — a dedicated permission, not general user management — and every
revocation is written to the admin log.

Deactivating an account also cuts its tokens, and reactivating does **not** bring them back: the
person authorises again. Full details in `docs/mcp-onboarding.md`.

## Deliberate limits

* Publication over MCP is off unless Opal turns it on, and needs a scope no existing token has.
* No tool creates a gallery category.
* No tool ticks the privacy acknowledgement, and no assistant may claim it on a person's behalf.
* No tool returns an original file, and no preview gets a URL.
* No tool reads or writes anything outside the gallery.
* Nothing inspects photographs for faces, vehicle plates or personal information, and no text
  anywhere claims it does.
* External AI processing stays off until `OPAL_AI_EXTERNAL_PROCESSING` (background providers) or
  `OPAL_MCP_IMAGE_PREVIEW_ENABLED` (previews to MCP clients) is enabled, each of which needs
  Opal's approval.
* Nothing published over MCP is recorded as independently verified human approval, because it
  is not.

---

## Should this use a library instead?

Checked on 2026-12-22, because a hand-written authorization server is a liability unless it is
genuinely the better option.

**It is probably not, any more.** `django-oauth-toolkit` 3.4.2 (released 2026-12-03, old enough
for the project's two-week pin) now ships, built in, the things this module implements by hand:

| Requirement | django-oauth-toolkit 3.4.2 | This implementation |
|---|---|---|
| RFC 7591 dynamic client registration | built in since 3.4.0, opt-in via `DCR_ENABLED` | hand-written |
| RFC 8707 resource indicators, audience-bound tokens | built in | hand-written |
| RFC 9728 protected resource metadata | built in since 3.4.0 | hand-written |
| RFC 8414 authorization server metadata | built in since 3.4.0 | hand-written |
| PKCE | required by default | required, S256 only |
| Refresh token rotation | on by default | on |
| Revocation endpoint | built in | hand-written |

It also states that it supports the authorization-server role the MCP authorization specification
requires, as of 3.4.0.

Two places where this implementation is **stricter** than the toolkit's defaults, and which would
have to be configured if we move:

* **Audience matching.** The toolkit matches the `resource` value by prefix by default, so a token
  for `https://example.com/v1` is accepted at `https://example.com/v1/anything`. This module
  matches exactly. Moving would mean setting a custom
  `RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR`.
* **PKCE method.** The toolkit accepts `plain` unless
  `COMPLIANT_BCP_RFC9700_PKCE_METHOD = True`. This module only ever accepted S256.

Other things to settle before moving: the toolkit's `WWW-Authenticate` advertisement of the
metadata document is opt-in rather than automatic; registered confidential clients may introspect
by default; and its metadata endpoints live under `/o/` unless `metadata_urlpatterns` is mounted
at the root.

**Recommendation:** migrate to django-oauth-toolkit in a separate PR before the operational
release, not as part of this one. The case for it is maintenance, not correctness — this code is
tested and behaves correctly today, but it is 400 lines of security-sensitive protocol that
somebody has to keep current as the specification moves, and that is exactly the work a maintained
library exists to absorb. Doing it here would mean replacing a working, tested component in the
middle of getting a staging MVP running, which is the wrong order.

One caveat worth knowing: the toolkit's README currently carries a "Help Wanted" notice asking for
maintainers. That is a capacity signal rather than a sign of abandonment — it released twice in
2026 — but it is a reason to check its security advisories before adopting it, not after.
