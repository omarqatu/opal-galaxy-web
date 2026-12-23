# Can a photograph attached to a chat reach this server?

Checked on 2026-12-23, against each client's own current documentation, because the whole
conversational workflow would be shorter if the person could drop twenty photographs into Claude
instead of opening a browser.

**Conclusion: not yet, for this connector, in either client. Nothing was implemented.** The secure
upload page stays as it is, and the preview and publication work did not wait on this.

The thing to keep straight: a model being shown a photograph is not the same as the server being
able to fetch its bytes. The model sees an image the client rendered into its context. That tells
us nothing about whether an MCP server can get the original file, and the two clients answer that
question differently and both answer "no" for a connector like Opal's.

## The protocol itself

MCP revision 2025-06-18, which this server speaks, has no binary input type. Tool *results* may
carry `text`, `image`, `audio`, `resource_link` and embedded `resource` content; tool *arguments*
are plain JSON against an `inputSchema`. Sending a file in means base64 inside an argument, which
every public write-up treats as a convention rather than a feature, and which is impractical past
a few hundred kilobytes — a single phone photograph is 3–8 MB, so twenty of them is 80–200 MB of
base64 through a model's context. That is not a transport.

There is an experimental extension, `io.modelcontextprotocol/files`
([File Uploads and Downloads](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md)),
which does solve it properly: the bytes go from the client's infrastructure straight to a storage
URL the server hands back, never through the model. It needs MCP revision **2026-07-28**, which
this server does not yet speak. Its own documentation says to expect breaking changes.

## Claude

Anthropic documents this at
[claude.com/docs/connectors/building/files](https://claude.com/docs/connectors/building/files).
The mechanism is real and well specified: a tool marks an argument with `x-mcp-file`, Claude calls
the tool twice — once to be given an upload target, then again once Anthropic's servers have sent
the bytes to that target — and the server runs the tool on the second call.

The blockers are not technical:

* **Directory listing required.** Claude transfers files only for connectors people add from the
  Connectors Directory, at an address that exactly matches the listing. A connector added by URL —
  which is how Opal's is added, and the only way it can be added today — is not linked to a
  listing. Claude then sends it no files **and returns no error**: the file is silently dropped.
* **Approved file hosts.** Anthropic must approve, by review, every host that stores the
  connector's files, including this server's own host. That means submitting the connector to the
  directory first.
* **Revision 2026-07-28** over Streamable HTTP, alongside the revisions served today, and an SDK
  version that supports it.
* **Organisation settings.** On Team and Enterprise an Owner has to turn file uploads on, and some
  organisations cannot use the feature at all.

So the smallest compatible implementation is not small: it is "list the Opal connector in
Anthropic's public directory, pass review, and get its hosts approved". That is a decision for
Opal about a public listing, not an engineering task, and it is not obviously wanted — this
connector exists for one company's staff.

## ChatGPT

OpenAI's path runs through the Apps SDK. The app's **widget** uploads a user-selected file and
receives a `fileId`; a tool may declare a file parameter carrying `download_url` and `file_id`,
and the server fetches the bytes from that URL. Both halves assume an MCP App with a UI component.

This phase was explicitly told not to implement MCP Apps, and doing so for file transfer alone
would be a larger piece of work than the upload page it would replace. A private connector added
by URL, with no widget, receives no attachments.

## What is implemented instead

* The existing secure upload page: one request per file, each retried on its own, EXIF and GPS
  stripped on arrival, privacy notice enforced server-side before any byte is accepted.
* `opal_gallery_get_preview`, which closes most of the gap the attachment question was really
  about. The person uploads in the browser; the assistant then *looks at* each photograph and
  writes the text, with no Gemini call and no second tool.

## When to look again

Revisit if any of these changes:

1. Opal decides to list the connector in the Claude Connectors Directory for its own reasons. File
   transfers then become a few days' work rather than a policy question.
2. `io.modelcontextprotocol/files` leaves experimental status and clients support it for
   self-hosted connectors.
3. The server moves to MCP revision 2026-07-28 for other reasons.

Until then, implementing anything here would mean building against a mechanism that drops files
silently, which is worse than not having it.
