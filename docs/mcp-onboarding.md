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
| Edit photographs already on the site | ❌ | ✅ |
| Revoke another person's MCP connections | ❌ | ❌ |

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

## Site-wide settings, not per person

| Variable | What it allows |
|---|---|
| `OPAL_MCP_IMAGE_PREVIEW_ENABLED` | Assistants may see photographs that are not published yet |
| `OPAL_MCP_PUBLICATION_ENABLED` | Publishing over MCP at all, and the consent tick box |
| `OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED` + `OPAL_MCP_ATTACHMENT_HOSTS` | Uploading a photograph attached to a conversation |

All three are off by default and apply to everyone at once. Adding a person changes nothing in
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
| The publication tools are missing from the tool list | The token has no `gallery:publish`. It cannot be added to an existing token: disconnect, reconnect, tick the box |
| "This account has no gallery permissions" | They are in neither group |
| "No batch …" for a batch that exists | It belongs to somebody else and the account is not a publisher |

## What the server cannot tell you

A tool call arrives as a tool call. The server verifies the OAuth identity, the scope, the Wagtail
permission and the photographs — it does not and cannot verify that the person in the conversation
agreed to what was done in their name. Every publication over MCP is recorded with
`independently_verified_approval = false` for that reason. Browser publications are recorded as
verified, because a signed-in person clicking Publish on a confirmation screen is the strongest
evidence this system collects.

Give the publisher role to people whose judgement you would trust with the browser page, because
that is the trust it actually represents.
