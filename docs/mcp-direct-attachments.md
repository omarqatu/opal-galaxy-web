# Can a photograph attached to a chat reach this server?

Re-checked on 2026-12-23 against each client's own current documentation, after an earlier reading
of this page got ChatGPT wrong.

**Correction.** The first version of this page said ChatGPT's path "runs through the Apps SDK
widget". That is wrong. OpenAI documents file inputs on the **tool descriptor**, not on a UI
component, and says plainly that *"Custom UI is optional"* and *"Keep the MCP tools useful without
a component so ChatGPT and Codex can complete the workflow without UI."* The earlier conclusion
rested on a third-party summary rather than on the reference page, and it ruled out something that
is worth trying.

| | Claude | ChatGPT |
|---|---|---|
| Documented mechanism | `io.modelcontextprotocol/files` | `_meta["openai/fileParams"]` |
| Needs a UI component | no | **no** |
| Needs a public directory listing | **yes** | not stated |
| Usable by a connector added by URL | **no** | UNCONFIRMED — worth testing |
| Built here | no | yes, experimental, flag-gated |

The thing to keep straight throughout: a model being *shown* a photograph is not the server being
able to *fetch* it. The model sees a rendering in its context. Whether the server can get the
original file is a separate question that the two clients answer differently.

## The protocol itself

MCP revision 2025-06-18, which this server speaks, has no binary input type: tool *results* may
carry `text`, `image`, `audio`, `resource_link` and embedded `resource`, but tool *arguments* are
plain JSON. Both clients therefore solve this above the protocol, in their own way, and the two
ways have nothing in common.

Base64 in an argument is not a third way. A 3 MB photograph is about 4 MB of base64, which is on
the order of a million tokens through a model's context — and the model does not have the bytes to
emit in the first place. It is ruled out on both counts, and the project rule against it stands.

## ChatGPT — implemented, experimental

From <https://developers.openai.com/plugins/reference>:

* The key is `_meta["openai/fileParams"]` on the **tool descriptor**, type `string[]`, described as
  *"List of top-level input fields that represent files"*. The example is
  `"_meta": { "openai/fileParams": ["file"] }` beside `inputSchema`.
* The file object is declared in `inputSchema` through `$defs` and referenced with `$ref`.
* All four of `download_url`, `file_id`, `mime_type`, `file_name` must be declared;
  `download_url` and `file_id` must be **required**; `mime_type` and `file_name` must **not** be.
  A schema that breaks these rules is rejected by their tool scan and at submission.
* ChatGPT passes *"with snake case fields"* and *"always includes `download_url` and `file_id`; it
  may omit `mime_type` and `file_name`"*.
* For several files, the top-level field becomes an array with the same object in `items`.

**UNCONFIRMED, and the reason this ships behind a flag:** which host `download_url` points at, how
long it lives, whether it needs a credential, whether a plain developer-mode connector added by URL
receives file values at all, and whether any size, count or MIME limits apply. None of that is in
the documentation. Only a real client answers it.

### What was built

`opal_gallery_upload_attachment`, `gallery:write`, hidden unless
`OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED` is on. One photograph per call. It reuses the whole existing
path and adds nothing to it: `storage.prepare` validates the file and rebuilds it from the pixels
so EXIF and GPS cannot survive, `PhotoBatch.accept_item` applies the per-batch lock and the
50-photograph limit, and the `(batch, sha256)` constraint catches duplicates.

The one genuinely new thing is `sitemcp/fetching.py`, which fetches a URL something else chose.
That is a request-forgery primitive unless it is fenced, so:

* **An allowlist of exact hosts**, `OPAL_MCP_ATTACHMENT_HOSTS`, **empty by default.** Not a
  pattern, not "any https". The host ChatGPT uses is undocumented, and a guess written into the
  code would read as knowledge.
* **Every resolved address must be public.** An allowlist entry is not a promise about where the
  name points today — loopback, private ranges, link-local and the cloud metadata address are all
  refused.
* **Redirects are followed by hand, at most twice, each hop re-checked from scratch**, allowlist
  included. Letting the HTTP library follow them would apply the allowlist to the first URL only.
* **Bounded in time and bytes**, streamed and abandoned mid-download the moment it is over the
  limit, so a server that lies about `Content-Length` cannot fill the disk.
* **The URL never appears anywhere** — not in a log, not in a response, not in an error. A signed
  download URL is a credential while it lives. A refusal names the **host** only, because a
  hostname is not a secret and is exactly what someone needs to decide whether to allow it.

### The privacy acknowledgement still needs a browser, once

The notice is enforced server-side per file, and no tool and no assistant may tick it. So the first
photograph in a batch is refused with a link to the upload page; once a person has read the notice
and ticked the box there, the rest of that batch can be attached in the conversation.

This is the existing product rule, unchanged. Removing the browser step entirely would mean
changing it, which is Opal's decision and not an implementation detail.

### How to find out whether it works

1. Deploy, then set on the application: `OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=1`. Leave
   `OPAL_MCP_ATTACHMENT_HOSTS` empty for the first run.
2. Add the server to ChatGPT as a custom MCP connector at `https://opalgalaxy.ae/mcp` and sign in.
3. `opal_gallery_create_batch`, then open the upload URL once and tick the privacy confirmation.
4. Attach a photograph you own to the conversation and ask it to upload it to that batch.
5. Read the refusal. There are three informative outcomes:
   * **"The host X is not allowed"** — it works. ChatGPT supplied a real `download_url`, and `X`
     is the host to put in `OPAL_MCP_ATTACHMENT_HOSTS`. Set it, redeploy, try again.
   * **"did not attach the file"** — the tool was called with no `download_url`. ChatGPT did not
     supply the file to a connector added by URL.
   * **The tool is never called, or ChatGPT says it cannot** — the mechanism is not available
     here at all.
6. Record which one happened. That is the answer to the UNCONFIRMED question above, and it belongs
   in this file.

The host is the only thing the first run reveals, and revealing it is safe and deliberate: without
it the allowlist cannot be filled, and the alternative — logging the URL — would log a credential.

## Claude — still no route for this connector

From <https://claude.com/docs/connectors/building/files>:

* *"Claude transfers files for connectors that people add from the Connectors Directory."*
* *"Adding your server by URL doesn't link the connector to your listing."*
* *"If a connector isn't linked, Claude sends it no files and removes any files from its tools'
  results. **Your server receives no error.**"*
* *"To test with Claude, you need a published directory listing with approved hosts."*

A private, unlisted or organisation-only listing is **UNCONFIRMED** — no page describes one. A
Team or Enterprise owner adding a connector "for the organization" still adds it from the
directory.

### MCP Apps are not the fallback

Worth stating plainly, because it is the natural guess: **Claude documents no way for an MCP App
view to upload a file to its server.** `app.downloadFile` exists and goes the other way. The only
documented upload path is Claude calling a tool with an `x-mcp-file` argument — the same
directory-gated route. Whether `app.callServerTool` could carry bytes is UNCONFIRMED.

One untested possibility remains: an App view is a web view, so it could in principle render a
plain file input that posts to this server directly. That is not a documented capability, embedded
websites *"aren't available in every organization"*, and for directory connectors they need a
**Verified** listing. Nothing has been built on it.

### What the directory route would cost

Recorded so the decision can be made on facts, not estimated again later:

* Submit at `claude.ai/directory/manage`; automatic scan approves as a **Community** connector;
  **Publish** is a separate step. Human review for some submissions, *"review times vary with
  queue volume"* — no timeline given.
* Listing materials: documentation URL, privacy policy URL, support contact, icon, permanent slug,
  seven compliance acknowledgements, and confirmation that every tool has been run.
* Separately, **file hosts approved by review** (up to 50). Changing a server URL pauses them.
* **MCP revision 2026-07-28** over Streamable HTTP alongside what we serve now; an SDK that
  supports it; `io.modelcontextprotocol/files` advertised in `server/discover` within two seconds;
  a two-call `input_required` flow; strict rules on the storage target; 10 files per call; a reply
  within 60 seconds.
* The extension is experimental: *"Expect breaking changes to the extension."*
* Some organisations cannot use file transfers at all — HIPAA settings, zero data retention,
  customer-managed keys, an IP allowlist.

**Nothing has been submitted, and nothing will be without Omar's explicit approval.**

## What stays either way

The browser upload page remains, and remains the only route that works in every client. It is not
a stopgap: it is where the privacy notice is read and ticked, and that is a person's job.
`opal_gallery_get_preview` already removes the larger part of the friction — the person uploads,
and the assistant then looks at each photograph and writes the bilingual text itself.
