# Albums, seen from the Site MCP

The gallery tools were written when the feed was the only way onto the site, so "published"
and "has a card of its own" were the same question and `feed_photos()` answered both. An
album can show a photograph deliberately kept out of the feed, and since photographs
uploaded into an album arrive that way by default, that is most of them.

## What changed, and why it mattered

| | Before | Now |
|---|---|---|
| What counts as published | in the feed | **visible anywhere**: its own card, or a published album |
| `describe()` | `published` only | `published`, plus `in_feed` and `albums` saying where |
| Unpublishing an album photograph | **refused** as "already not published" | works, and says what the album loses |
| Home page impact | photographs only, re-derived | the real selection, albums included |
| Home page slots | photographs that asked for one | the cards actually shown |

The second row of that table is the one that mattered. The tool whose whole purpose is
removing things from public view was declining to remove the things that were actually
public.

`is_visible_anywhere` and `publicly_visible_photos()` were written in PR1 for exactly this,
and the docstring on the first already said it was "the one the unpublication tools have to
ask before they tell somebody a photograph is not published".

## Typed card identities

An album id and a photograph id are different numbers in different tables.
`core.albums.Card` says so in its own docstring and warns that code forgetting which it
holds "will look up the wrong row without erroring".

That is precisely what had happened. `homepage_photo_ids()` read every card's `pk` into a
list of that name, so an album in slot one was reported as a photograph carrying the album's
id — and whichever unrelated photograph happened to have that number was described as being
on the home page.

`homepage_cards()` now returns `[{"kind": "album"|"photo", "id": 7}, …]`.
`homepage_photo_ids()` keeps its name and its meaning by filtering to photographs, which is
what callers always thought they were getting.

## Predicting the home page by trying it

`_homepage_effect` used to predict the result by re-deriving the selection from photographs
alone, with a hand-copied ordering. Three rules to keep in step with the real ones, and they
were already out of step: it could not see an album losing a slot, falling back to another
cover, or emptying and dropping off the page.

It now applies the withdrawal inside a **savepoint**, asks the shared selection what the page
looks like, and rolls the savepoint back. Whatever the rules are, it reports them, because it
is them. A test predicts, executes, and asserts the two agree; another asserts the simulation
leaves nothing behind.

It reports `albums_emptied` and `albums_changing_cover` beside the card lists, and both are
named in the summary a person has read back to them — not only in the JSON.

## A confirmation covers placements too

A prepared request binds each photograph's `fingerprint`, which covers its text, its file and
its settings, and says nothing about **where it is placed**. An album published, unpublished,
or edited to add or drop the photograph between the summary and the confirmation changes what
the person agreed to while leaving the fingerprint untouched.

So `albums_version` — the sorted ids of the public albums showing it — is bound as well, and
re-checked at execution. A mismatch refuses the confirmation and asks for a fresh one.

Two things it deliberately does not do. An unrelated album changing does not invalidate
anything, because a confirmation that went stale whenever anything anywhere moved is one
nobody could use. And an album-only photograph whose album was unpublished in between is
**already off the site**, so it is reported `already_unpublished` rather than refused: the
person asked for it to be down, and it is.

## `opal_gallery_list_items`: what happened, and what is true now

These are two questions and the tool used to answer only the first while looking like it
answered both.

`published` means **a photograph was created from this batch item**. It is a fact about the
past, it stays true, and it is how a caller knows the upload went through. It is unchanged.

Whether a visitor can see that photograph *today* is a different question — it may have been
unpublished, archived, or be an album-only photograph whose album is still a draft — and it
is answered beside it by `currently_public`, `visibility_state`, `in_feed` and `albums`,
present only once there is a photograph to ask about.

## Compatibility

No key any client reads has changed meaning or disappeared. The 594 MCP tests that existed
before this work pass untouched, which is the claim; the new keys sit beside the old ones.

`published` in `describe()` is still a boolean and now means what it says.
