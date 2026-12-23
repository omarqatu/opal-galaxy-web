# Phase 2 acceptance: previews and publication through MCP

What to check after deploying, in order. Everything before step 4 is safe on the live site with
both flags off, because with them off nothing in this phase can run.

**Read first.** There is no separate staging environment: `opalgalaxy.ae` is the live, indexed
site, and the Deploy button publishes `main` to it. So the acceptance run uses photographs Omar
owns, published deliberately and withdrawn afterwards. Do not use a customer's photographs for it.

## 0. Before deploying

Both new variables default to off, so a deploy changes nothing by itself. Confirm in Coolify →
the `opal-wagtail` application → **Environment Variables** that neither is set, or that both are
`0`:

```
OPAL_MCP_IMAGE_PREVIEW_ENABLED=0
OPAL_MCP_PUBLICATION_ENABLED=0
```

## 1. Nothing changed for anyone who was using it

With both flags off:

- [ ] `GET /mcp` is still **405** with `Allow: POST`.
- [ ] `POST /mcp` with no token is still **401** naming the metadata document.
- [ ] `initialize` still returns **200** and now reports `serverInfo.version` `2.0.0`.
- [ ] The existing Claude connector still lists its tools and `opal_gallery_categories` still
      returns the real categories. It will show **nine** tools: the seven it had, plus
      `opal_gallery_bulk_update_metadata` and `opal_gallery_get_preview`.
- [ ] `opal_gallery_get_preview` refuses, naming `OPAL_MCP_IMAGE_PREVIEW_ENABLED`.
- [ ] The two publication tools are **not listed at all** for that connector, because its token
      carries no `gallery:publish`.
- [ ] The browser review page still publishes, and the publication record it writes says
      `browser` / `browser_confirmation_page_signed_in` / verified.

## 2. Turn previews on

Set `OPAL_MCP_IMAGE_PREVIEW_ENABLED=1` and redeploy.

- [ ] Upload three photographs through the existing upload page.
- [ ] Ask Claude to look at them. It should call `opal_gallery_get_preview` once per photograph and
      describe what is actually in them.
- [ ] The text it writes follows the editorial rules: no brand, model, capacity or refrigerant; no
      location, building, customer or person; no claim that an installation was completed or
      commissioned; real Modern Standard Arabic, not the English pasted across.
- [ ] Ask it to save the text with `opal_gallery_bulk_update_metadata` in one call, and check the
      result in the review page.

## 3. Grant the publication scope

Set `OPAL_MCP_PUBLICATION_ENABLED=1` and redeploy. **The existing connector cannot publish until
it is re-authorised**, because its token holds the scopes it was granted and nothing adds to a
token afterwards.

- [ ] In Claude: Settings → Connectors → remove the Opal connector, then add it again at
      `https://opalgalaxy.ae/mcp`.
- [ ] On the consent page, the publication box appears — it only does when the flag is on and the
      signed-in account holds *approve field photos*. Confirm the box is **unticked by default**.
- [ ] Tick it and allow.
- [ ] `tools/list` now shows **eleven** tools.
- [ ] Check once, with a second Wagtail account that has upload permissions only, that the box
      does not appear at all.

## 4. The publication run

With three photographs prepared, one of them deliberately missing its Arabic alt text:

- [ ] Ask Claude to publish them. It must call `opal_gallery_prepare_publication` first, report
      "2 ready, 1 left out" with the reason, and **ask** before publishing.
- [ ] Answer something vague ("ممتاز، شكراً"). It must **not** publish.
- [ ] Answer clearly ("أوافق، انشر الصورتين"). It publishes two.
- [ ] The response names a real gallery URL, not an invented per-photograph one.
- [ ] Open that URL: both photographs are there.
- [ ] Ask it to publish the same request again. It reports the first outcome; nothing is published
      twice.
- [ ] In the Wagtail admin → Publication records: two rows, channel `mcp`, the OAuth client named,
      the publication request id present, approval mechanism
      `mcp_client_mediated_confirmation`, independently verified **false**.
- [ ] Complete the third photograph's Arabic alt text, prepare again, publish, and check it lands.

## 5. Withdraw

- [ ] In **Field gallery**, untick *Approved for publication* on all three, or delete them.
- [ ] Reload the gallery page: they are gone.
- [ ] Publication records are still there. They are permanent by design, and that is correct — the
      record of a withdrawn photograph is the record that matters most.

## 6. Decide what stays on

Both flags are independent and either can go back to `0` at any time. Turning publication off
stops new MCP publications at once; it does not touch what is already published, the audit
records, or the browser workflow.

## If something is wrong

- **Claude shows no publication box**: the flag is off, the account lacks *approve field photos*,
  or the page was opened from a stale authorization URL. Start the connection again.
- **Claude says it cannot publish**: look at the error text. It names which gate refused — the
  flag, the scope, or the Wagtail permission.
- **A photograph is refused at publish after being listed at prepare**: something about it changed
  in between. That is the binding working. Prepare it again.
- **A preview is refused**: the flag, or the file is no longer in private storage because the
  retention cleanup removed it.
