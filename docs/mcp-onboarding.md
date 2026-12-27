# Giving someone access to the gallery over MCP

Two roles, created once in the Wagtail admin, then one account per person. Nothing here needs a
shell, a migration or a deploy.

The permissions below are the **minimum**. They were arrived at by taking each one away and
checking what broke; a test asserts every line of this page.

## The two roles

Create both once: **Settings → Groups → Add a group**.

### Gallery Editor — uploads, describes, publishes nothing

| Where in the form | Tick |
|---|---|
| Admin | **Can access Wagtail admin** |
| Field photo | **Can add** |
| Collection permissions → *Field gallery* → Images | **Add** |

That is all of it. Specifically **not**:

- *Can change field photo* — this is permission to edit photographs that are **already on the
  site**, including whether they are featured and whether they appear on the home page. An editor
  has no need of it, and without it there is no edit form for them to reach. Leaving it off is why
  "can an editor change published content?" has a one-word answer.
- *Can approve field photos* — the publication permission.
- *Can delete field photo* — nothing in the gallery workflow uses it.

### Gallery Publisher — everything the editor does, plus publishing

Everything above, plus:

| Where in the form | Tick |
|---|---|
| Field photo | **Can change** · **Can approve field photos** |

*Can change* is included here because a publisher does maintain the live gallery: reordering,
featuring, fixing a caption after the fact.

### What each role can do

| | Editor | Publisher |
|---|---|---|
| Create batches, upload, describe, preview | ✅ | ✅ |
| See and edit **their own** batches | ✅ | ✅ |
| See and edit **anyone's** batches | ❌ | ✅ |
| Prepare and publish | ❌ | ✅ |
| Browse and search the **published** gallery | ✅ | ✅ |
| Preview a **published** photograph | ✅ | ✅ |
| Prepare and execute an **unpublication** | ❌ | ✅ |
| Edit photographs already on the site | ❌ | ✅ |
| Revoke another person's MCP connections | ❌ | ❌ |

Browsing and previewing what is already on the public website needs no more than a gallery role,
because it is already on the public website. Taking something off it needs *Can approve field
photos* — the same permission that put it there, because it is literally the same tick box being
cleared. No new Django permission was added for unpublishing, so an existing Gallery Publisher
needs nothing done to their account.

Uploading into a batch and cancelling it are **always** the owner's alone, publisher included.
Reviewing someone else's work is not the same as adding to it.

## Adding a person

1. **Settings → Users → Add a user.** Put them in **Gallery Editor** or **Gallery Publisher**.
2. Give them the login and ask them to change the password.
3. **Have them sign in at `https://opalgalaxy.ae/admin/` once, before touching their AI client.**
   This is where a missing *Can access Wagtail admin* shows up as a plain login failure instead of
   as a confusing error inside Claude or ChatGPT later.
4. In Claude or ChatGPT: add a custom connector at `https://opalgalaxy.ae/mcp`, sign in with
   **their own** account, and press **Allow**.
   - A publisher must also tick **"Allow this application to publish photographs I approve in its
     conversation"** on that page. It appears only for an account that holds *Can approve field
     photos*, and only while publication over MCP is switched on.
5. Acceptance, in their own session:
   - `opal_gallery_categories` returns the real categories;
   - `opal_gallery_create_batch` returns an upload URL; they open it, read the privacy notice and
     tick it — **nobody else can tick it for them, and no assistant may claim it was ticked**;
   - a photograph uploads, previews and takes bilingual text;
   - `opal_gallery_prepare_publication` **is refused for an editor** and succeeds for a publisher.

That last line is the test that the roles are actually different. Run it.

## Taking access away

| Situation | What to do | Effect |
|---|---|---|
| Connector went somewhere it should not | **MCP connections → Revoke all** | Connections cut, account untouched. They can reconnect by authorising again. |
| Person changes role | Change their group | Immediate, on the next tool call. A prepared publication from when they were a publisher is refused. |
| Person leaves | **Settings → Users →** untick **Active** | Every connection is cut and every call refused. |

Three things worth knowing:

- **Permissions are checked on every call**, against the account as it is at that moment. Removing
  a permission does not wait for a token to expire, and the refresh token will not mint a new one.
- **Deactivating cuts the tokens, it does not pause them.** Ticking *Active* again does not bring
  the old connections back; the person authorises again. This is deliberate.
- **Revoking is not disabling.** It exists for the case where the connection is the problem and the
  person is not.

Every revocation from that page is written to the admin log: who did it, to whom, how many
connections, when.

## Who may revoke

A dedicated permission, **Can revoke a user's MCP connections**, under *Sitemcp* in the group
editor. Deliberately not the same as managing users: editing accounts and severing their
connectors are different acts, and whoever is trusted with one is not automatically trusted with
the other. Superusers have it implicitly.

## Unpublishing: the extra step nobody can skip

A Gallery Publisher's Wagtail permissions are enough to unpublish **in the admin**. Doing it from
Claude or ChatGPT needs two more things, and both are deliberate:

1. `OPAL_MCP_UNPUBLICATION_ENABLED=1` on the application in Coolify (see below). Off by default.
2. A connector authorised **again**, ticking the new box *"Allow this application to unpublish
   photographs I confirm in its conversation"*.

The second point matters when somebody says "but it already has permission". It does not. The
`gallery:unpublish` scope is separate from `gallery:publish`, and what a person agreed to when
they connected was publishing. Their existing connector keeps working for everything it does
today and simply will not list the two unpublication tools. To grant them: remove the connector in
the client, add it again, and tick **both** boxes on the consent page. Nothing about the account,
the group or the permissions changes.

If the tick box is not on the consent page, one of two things is true: the flag is off, or the
account does not hold *Can approve field photos*. The page does not offer a capability the account
could not use.

## Albums: four more boxes (P3)

Managing albums from Claude or ChatGPT is its own consent too, and works the same way. With
`OPAL_MCP_ALBUMS_ENABLED=1` in Coolify, a person who reconnects sees:

* **Albums** -- for both roles. Lets the assistant list, read and search albums, create them as
  drafts, and add, remove, reorder and front photographs. Nothing it does reaches the website.
* **Publishing albums** -- Gallery Publishers only, and only when `OPAL_MCP_PUBLICATION_ENABLED`
  and `OPAL_GALLERY_ALBUMS_ENABLED` are on. Publishing can approve the photographs the person
  names; the summary says where each will then appear.
* **Unpublishing albums** -- Gallery Publishers only, when `OPAL_MCP_UNPUBLICATION_ENABLED` is on.
* **Gallery feed** -- Gallery Publishers only, when `OPAL_MCP_PUBLICATION_ENABLED` (to show) or
  `OPAL_MCP_UNPUBLICATION_ENABLED` (to hide) is on. Lets the assistant show or hide an approved
  photograph's own card in the gallery feed after the person confirms a summary; never approves,
  unapproves or touches albums. Independent of the other boxes.
  It deletes nothing.

The two publishing boxes do nothing unless **Albums** is ticked too. A Gallery Editor who ticks
everything still cannot publish: Wagtail refuses, whatever the connection holds. Existing
connectors are not affected and do not list the album tools until reconnected.

Full details, including what to check on staging: [mcp-albums.md](mcp-albums.md).

## Adding brands to product categories: one more box (P4.1)

Catalogue expansion — letting an assistant propose, and a publisher confirm, adding an existing
brand to an existing product category — is its own consent and its own role:

1. The account is added **by hand** to the *Catalogue expanders* group (created by
   `python manage.py content_permissions --apply`; the command never adds anyone), on top of its
   content group (editors propose; publishers also publish).
2. The connector is authorised **again**, ticking *"Adding brands to product categories"*
   together with the Website content box. Existing connections never gain it.

The box appears only when `OPAL_MCP_CONTENT_ENABLED` and `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED`
are both on and the account holds the role. Removing the account from the group stops it at
once, including publications already prepared. Details and the staging checklist:
[content-mcp-catalogue-expansion.md](content-mcp-catalogue-expansion.md).

## Site-wide settings, not per person

| Variable | What it allows |
|---|---|
| `OPAL_MCP_IMAGE_PREVIEW_ENABLED` | Assistants may see photographs that are not published yet |
| `OPAL_MCP_PUBLICATION_ENABLED` | Publishing over MCP at all, and the publishing consent tick box |
| `OPAL_MCP_UNPUBLICATION_ENABLED` | Unpublishing over MCP at all, and its own consent tick box |
| `OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED` + `OPAL_MCP_ATTACHMENT_HOSTS` | Uploading a photograph attached to a conversation |
| `OPAL_MCP_ALBUMS_ENABLED` | Album management over MCP, and the three album consent tick boxes |
| `OPAL_MCP_CONTENT_ENABLED` | Content MCP (existing website content) and its consent boxes |
| `OPAL_MCP_CATALOGUE_EXPANSION_ENABLED` | Adding brands to product categories, and its consent box (needs Content MCP on) |

All of them are off by default and apply to everyone at once. Adding a person changes nothing in
Coolify.

## The two clients are not the same

- **ChatGPT** can upload a photograph attached to the conversation.
- **Claude** cannot, and no setting changes that: Claude transfers files only for connectors listed
  in its own directory, and for any other connector it drops them without an error. Claude users
  upload through the browser page. See `docs/mcp-direct-attachments.md`.

Both can preview, describe and publish.

## When something does not work

| Symptom | Cause |
|---|---|
| Cannot complete the sign-in when connecting | No *Can access Wagtail admin* |
| "This account cannot upload gallery photographs" | No *Can add field photo*, or no **Add images on the Field gallery collection** — permission on a different collection does not count |
| No publication tick box on the consent page | `OPAL_MCP_PUBLICATION_ENABLED` is off, or the account has no *Can approve field photos* |
| No unpublication tick box on the consent page | `OPAL_MCP_UNPUBLICATION_ENABLED` is off, or the account has no *Can approve field photos* |
| The client cannot see the unpublication tools | The connector was authorised before the box existed, or without ticking it: remove it and add it again |
| "This token does not carry the gallery:unpublish scope" | The same thing, said by the server |
| The publication tools are missing from the tool list | The token has no `gallery:publish`. It cannot be added to an existing token: disconnect, reconnect, tick the box |
| "This account has no gallery permissions" | They are in neither group |
| "No batch …" for a batch that exists | It belongs to somebody else and the account is not a publisher |

## Unpublishing is not deleting

Worth saying to anyone who will use it, because the words are easy to mix up:

- **Unpublishing** clears *Approved for publication*. The photograph leaves the gallery page, its
  category filters, the featured row and the home page, in both languages, immediately. Everything
  else stays: the image, its text, its settings, and the record of its publication. Putting it
  back is one tick in **Field gallery**, by hand — nothing republishes automatically.
- **Deleting** is a Wagtail admin action and is not available over MCP at all, to anyone, in any
  role, with any flag.

One honest caveat to pass on: unpublishing removes photographs from the gallery **listings**. The
image files are not deleted and are not password-protected, so somebody who already has a direct
image link can still open it. If a photograph must be unreachable rather than merely unlisted,
delete the image in Wagtail.

## What the server cannot tell you

A tool call arrives as a tool call. The server verifies the OAuth identity, the scope, the Wagtail
permission and the photographs — it does not and cannot verify that the person in the conversation
agreed to what was done in their name. Every publication over MCP is recorded with
`independently_verified_approval = false` for that reason. Browser publications are recorded as
verified, because a signed-in person clicking Publish on a confirmation screen is the strongest
evidence this system collects.

Give the publisher role to people whose judgement you would trust with the browser page, because
that is the trust it actually represents.
