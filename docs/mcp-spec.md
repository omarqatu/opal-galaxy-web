# Opal Galaxy Site MCP v1

A remote MCP server built into the Wagtail site. It lets someone ask Claude or ChatGPT to start a
photograph upload for the field gallery, then hands them a link to do the parts that need a person:
confirming the privacy notice, and approving what gets published.

Endpoint: `https://opalgalaxy.ae/mcp`.

**There is no staging environment.** `opalgalaxy.ae` is the live, indexed site; `opalgalaxy.ae` redirects to it. See `docs/staging-readiness.md` §0.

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

Scopes: `gallery:read`, `gallery:write`. `offline_access` is understood but deliberately not listed
in the resource's `scopes_supported`, as the specification advises.

## The tools

Seven. Six were proposed; `opal_gallery_categories` was added because the metadata rules forbid
inventing a category and a client cannot choose from a list it has never seen.

| Tool | Scope | Read-only |
|---|---|---|
| `opal_gallery_create_batch` | `gallery:write` | no |
| `opal_gallery_batch_status` | `gallery:read` | yes |
| `opal_gallery_list_items` | `gallery:read` | yes |
| `opal_gallery_update_metadata` | `gallery:write` | no |
| `opal_gallery_review` | `gallery:read` | yes |
| `opal_gallery_cancel_batch` | `gallery:write` | no |
| `opal_gallery_categories` | `gallery:read` | yes |

Read-only tools carry `readOnlyHint`. ChatGPT treats a tool **without** that hint as a write and
asks the person before each call, which is the behaviour we want for the four that are not.

**There is no publishing tool, and that is the point.** `opal_gallery_review` returns a link to the
review page; publication happens there, signed in, behind `core.approve_fieldphoto`. A tool that
published would let a model turn a sentence into a public photograph of a customer's premises, and
no amount of careful prompt wording makes that safe. A test asserts that no sequence of tool calls
publishes anything, and that no tool takes `approved_for_publication`, `featured` or
`show_on_homepage`.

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
2. URL: `https://opalgalaxy.ae/mcp` — the endpoint itself, with the path.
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
SITE_BASE_URL=https://opalgalaxy.ae   # the OAuth issuer; must be exact, no trailing slash
```

`SITE_BASE_URL` is the issuer identifier **and** the base of the canonical resource
`https://opalgalaxy.ae/mcp`. It must match what clients reach, exactly, or discovery fails:
the `issuer` in the metadata has to be identical to the URL the metadata was fetched from.

For the AI metadata settings, see `docs/photo-batches.md` and `.env.example`.

## Scheduled commands

```bash
python manage.py process_photo_batches    # suggest metadata; every few minutes
python manage.py cleanup_photo_batches    # retention; daily
```

Both are safe to run at any time, alongside the site and alongside each other.

## Staging verification

After deploying, check in order:

```bash
curl -s https://opalgalaxy.ae/.well-known/oauth-protected-resource
curl -s https://opalgalaxy.ae/.well-known/oauth-authorization-server
curl -si -X POST https://opalgalaxy.ae/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | head -20
```

The first two must return JSON whose `issuer` and `resource` are the real staging URLs. The third
must return **401** with a `WWW-Authenticate` header naming the metadata document. Then add the
connector in Claude and confirm that the consent page appears and that `opal_gallery_categories`
returns the real categories.

## Deliberate limits

* No tool publishes anything.
* No tool creates a gallery category.
* No tool reads or writes anything outside the gallery.
* Nothing inspects photographs for faces, vehicle plates or personal information, and no text
  anywhere claims it does.
* External AI processing stays off until `OPAL_AI_EXTERNAL_PROCESSING` is enabled, which needs
  Opal's written approval.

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
