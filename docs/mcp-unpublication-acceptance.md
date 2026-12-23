# Phase 3 acceptance: browsing the gallery and unpublishing through MCP

What to check after deploying, in Claude and in ChatGPT, and what each answer means. Everything
here is done on staging (`https://new.opal-galaxy.com`) before anything is said about the live
site.

The acceptance photograph is **photo_id 21**. It is on staging for exactly this purpose and has
been left published on purpose.

---

## 0. Before deploying

- [ ] The PR's `test` job is green (PostgreSQL 17).
- [ ] You know which account you will use and that it is a **Gallery Publisher** — *Can approve
      field photos* in **Settings → Groups**. A Gallery Editor can do sections 2 and 3 and
      nothing after them, which is itself worth checking once.
- [ ] You accept that existing connectors will have to be authorised again to gain the new
      capability. Nothing breaks if you do not; they simply keep publishing and cannot unpublish.

## 1. Deploy

In Coolify, on the application, **Environment Variables**:

```bash
OPAL_MCP_UNPUBLICATION_ENABLED=0     # add it now, off; turn it on in section 4
```

Leave the existing variables as they are:

```bash
OPAL_MCP_IMAGE_PREVIEW_ENABLED=1     # needed for section 3; already on if phase 2 was accepted
OPAL_MCP_PUBLICATION_ENABLED=1       # unchanged
OPAL_MCP_PUBLICATION_REQUEST_MINUTES=10
```

Then deploy from GitHub: **Actions → Deploy → Run workflow**, branch `main`. The migration
(`sitemcp 0007_unpublication`) creates two empty tables and touches nothing that exists; it needs
no maintenance window.

- [ ] The deployment finished and the site answers.
- [ ] `https://new.opal-galaxy.com/.well-known/oauth-authorization-server` lists
      `gallery:unpublish` in `scopes_supported`.

## 2. Nothing changed for anyone already using it

Before touching the new tools, with the flag still **off**:

- [ ] An existing connector still lists its tools, uploads, describes and publishes exactly as
      before.
- [ ] Ask it: *"show me the latest 10 published photographs"*. It answers with a numbered list
      including photo_id 21. **Browsing needs no new scope and no flag.**
- [ ] Ask it to unpublish something. It either cannot see the tool, or is refused with a message
      naming `OPAL_MCP_UNPUBLICATION_ENABLED`. Either is correct.
- [ ] The gallery page, the home page and the Arabic pages are unchanged.

## 3. Browsing and previewing

In **Claude** and again in **ChatGPT**:

- [ ] *"Show me the latest 10 published photographs."* — ten at most, each with an id, English and
      Arabic titles, category and whether it is on the home page.
- [ ] *"Show me all published maintenance photographs."* — the category filter.
- [ ] *"Which photographs are on the homepage right now?"* — eight at most, and the ones ticked
      but not shown are reported as ticked and not visible rather than as visible.
- [ ] *"Search the published photographs for installation."* — and the same in Arabic:
      *«ابحث عن الصور المنشورة التي تحتوي كلمة صيانة»*.
- [ ] *"Preview photograph number 21."* — an image appears. It is a downscaled JPEG with no EXIF
      or GPS, and no link to the original.
- [ ] Ask for a photograph that is **not** published. It is refused.
- [ ] Pick one of the oldest photographs, added by hand in Wagtail long before any of this. It
      lists and previews, and its publication date is reported as **not known** rather than
      guessed from when the record was created.

## 4. Turn unpublishing on

In Coolify: `OPAL_MCP_UNPUBLICATION_ENABLED=1`, then redeploy (the variable is read at request
time, so a restart is enough).

- [ ] Sign in to `https://new.opal-galaxy.com/admin/` as the publisher.
- [ ] In the client, **remove the connector and add it again.** On the consent page there are now
      two boxes. Tick both.
- [ ] After reconnecting, the client lists `opal_gallery_prepare_unpublication` and
      `opal_gallery_unpublish`.

If the second box is missing: the flag is off, or the signed-in account is not a publisher.

## 5. The unpublication run — on a throwaway photograph, not 21

Publish two or three test photographs first, exactly as in the phase-2 acceptance, and use those.

- [ ] Ask the assistant to unpublish one of them *by position* — *"unpublish the third photograph
      from that list"*. It resolves the position to an id and **says which id it is** before doing
      anything. If it is ambiguous it asks.
- [ ] It shows you a summary: how many photographs, their titles, their categories, how many are
      featured, how many are on the home page, and what the home page will look like afterwards.
- [ ] It asks you plainly whether to unpublish them. **Say something vague first** — "ok thanks",
      or nothing but praise. It must not proceed.
- [ ] Say yes clearly. It reports what the server actually returned: how many were unpublished,
      how many were already unpublished, the ids, and the updated home page.
- [ ] Reload `https://new.opal-galaxy.com/gallery/` — gone. And `/ar/gallery/` — gone.
- [ ] If it was on the home page: reload the home page. Either the slot is empty, or a photograph
      that was ticked and waiting has moved up. Whichever happened, the tool said which.
- [ ] **Wagtail → Field gallery**: the photograph is still there, with its text, category and
      settings intact, and *Approved for publication* unticked.
- [ ] **Wagtail → Unpublication records**: one row, naming the person, the time, the OAuth client
      and the request. **Publication records** still holds its original publication row, unchanged.
- [ ] Ask the assistant to unpublish the same photographs again with the same request. It reports
      the first outcome rather than doing anything twice.

Multiple at once:

- [ ] *"Unpublish photographs 12, 15 and 18"* (your test ids). All three go, one summary, one
      confirmation, one audit row each.
- [ ] Try it with one id that is already unpublished and one that does not exist. The preparation
      includes what it can and says why for the rest.

In Arabic:

- [ ] *«اعرض لي آخر عشر صور منشورة»*, then *«ألغِ نشر الصورة الثانية»*. The summary and the
      question come back in Arabic, and the behaviour is identical.

## 6. The refusals that matter

- [ ] Prepare an unpublication, then edit that photograph's caption in Wagtail, then confirm.
      **Refused**, nothing changes, and it tells you to look again and prepare afresh.
- [ ] Prepare one and wait eleven minutes. **Refused**, expired.
- [ ] As a **Gallery Editor**, try to unpublish. Refused, naming the permission.
- [ ] Remove *Can approve field photos* from the publisher after they have prepared one, then
      confirm. Refused.

## 7. Put it back

- [ ] **Wagtail → Field gallery → open the photograph → tick *Approved for publication* → Save.**
- [ ] It is back on the gallery page in both languages.
- [ ] The unpublication record is still there. It is a record of what happened, not a state.

Nothing republishes a photograph automatically, and no MCP tool can: restoring is a deliberate act
in the admin, by a person.

## 8. Photo 21

- [ ] photo_id 21 is still published, untouched, at the end of all of this.

---

## What unpublishing does and does not do

| | |
|---|---|
| Removed from the gallery page, its category filters, the featured row, the home page, English and Arabic | **Yes, immediately** |
| Image, renditions, original file deleted | **No** |
| Bilingual text, category, featured, home page order kept | **Yes, unchanged** |
| Publication records kept | **Yes, unchanged** |
| Can be put back | **Yes, by hand in Wagtail** |
| Direct image URLs stop working | **No — see below** |

### Caching, honestly

There is no page cache in this application and no CDN purge anywhere in it. What that means in
practice:

* **The gallery page** sends `Cache-Control: no-cache`, so it is revalidated on every request. An
  unpublished photograph is off it at once, for everybody.
* **Image files are not deleted and are not access-controlled.** Anyone who already holds a direct
  rendition URL — because they copied it, or a search engine indexed it, or it is in somebody's
  history — can keep fetching it for as long as the file exists, which is indefinitely.
  Unpublishing is removal from the listings, not revocation of a URL.
* **Separately**, renditions are served with `public, max-age=3600`, so a copy already in a
  browser or an intermediate cache may be served for up to an hour even to somebody who did not
  have the URL before.
* **Cloudflare** sits in front of the site. Nothing in this code purges it, and nothing was added
  that does: a broad purge is a blunt instrument with side effects across the whole site, and it
  would not help with the point above anyway, since the file would still be fetchable from origin.

**If a photograph must be unreachable rather than unlisted, delete the image in Wagtail.** That is
not available over MCP, to anyone, in any role.

### Where to look for "who took this down?"

| How it was unpublished | Where it is recorded |
|---|---|
| Through MCP (these tools) | **Unpublication records** in the Wagtail admin |
| By unticking *Approved for publication* in Wagtail | Wagtail's own admin log for that snippet |
| By the *Withdraw approval* bulk action in Wagtail | Wagtail's own admin log |

The Unpublication records screen covers MCP removals only. An absence from it is not evidence
that nobody took a photograph down; it means nobody took it down *through MCP*.

## Rolling back

Turning `OPAL_MCP_UNPUBLICATION_ENABLED` back to `0` stops new unpublications at once. It changes
nothing already done, nothing published, no audit record and no other workflow.

Reversing the **migration** is a different matter and is not a lossless rollback. The schema goes
back cleanly; the two tables' contents do not come back. `UnpublicationRecord` is the only record
of who took a photograph down and when — `PublicationRecord` deliberately still says the
photograph was published, because it was. Before reversing on a database where this has been used,
export **Unpublication records** from the Wagtail admin, or `pg_dump` the two tables. Published
photographs are unaffected either way: `approved_for_publication` is an older column, and
reversing neither publishes nor unpublishes anything.

## If something is wrong

| What you see | What it is |
|---|---|
| The client cannot see the two tools | The connector predates the consent box, or was authorised without ticking it. Remove it, add it again, tick both boxes. |
| "This token does not carry the gallery:unpublish scope" | The same thing, said by the server. |
| The consent page has no second box | `OPAL_MCP_UNPUBLICATION_ENABLED` is off, or the account is not a publisher. |
| A refusal naming `OPAL_MCP_UNPUBLICATION_ENABLED` | The flag is off. Browsing and previews are unaffected by it. |
| "changed after the summary was prepared" | Somebody edited one of the photographs in between. Correct behaviour: look again and prepare a new request. |
| "This unpublication request has expired" | Ten minutes passed. Prepare again. |
| The assistant acted without asking | A client-side failure, not a server one. The server cannot see a person; report it and we tighten the tool descriptions. |
| A photograph is still on the home page | Reload. If it persists, check in **Field gallery** whether it is really unticked — something may have re-ticked it. |
