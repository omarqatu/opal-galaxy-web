# Gallery visibility: approval, listing, archival

P1 of the media gallery work. It adds no feature a visitor can see; it separates two decisions
that one database column had been making together, so that albums can be built on top of it
without the first album breaking the gallery.

## The two decisions

`FieldPhoto.approved_for_publication` used to mean both of these at once:

1. **May the public see this at all?** The privacy judgement — no identifiable face, no vehicle
   number plate, or permission given, or the photo redacted. A person makes it, behind
   `core.approve_fieldphoto`.
2. **Does it get a card of its own in the gallery?** An editorial judgement about the shape of
   the gallery page.

While a photograph could appear in exactly one place, one column was a perfectly good answer.
Albums end that: a photograph will sit inside an album without having a card of its own, and
then the two questions have different answers for the same row.

| Column | Means | Default on a new photo |
|---|---|---|
| `approved_for_publication` | **The gate.** Nothing is shown to a visitor without it. | `False` |
| `show_in_feed` | A card of its own, in the gallery feed and the home page selection. | `True` |
| `archived_at` | Set: hidden everywhere, no file deleted. | `NULL` |

The permissive default on `show_in_feed` is safe because the gate is the other column: a new
photograph is invisible until a person approves it, exactly as before.

## The three rules

They live in `core/visibility.py` and nowhere else. Each has a predicate and a queryset built
from the same `Q` objects, and `core/test_visibility.py` walks all eight combinations of the
three stored values demanding that the two agree.

```
publicly visible      =  approved_for_publication  AND  show_in_feed  AND  not archived
available for an album=  approved_for_publication                     AND  not archived
approved              =  approved_for_publication
```

`state_of()` turns that into one word — `published`, `approved_not_listed`, `not_approved`,
`archived` — and the admin column, the "Where used" panel and the MCP tools all print that same
word. One fact, one vocabulary.

## Why the backfill sets `show_in_feed = True` everywhere

Visibility is the product of the two columns, so writing `True` into the new one everywhere makes
that product equal `approved_for_publication` — the rule that was in force the moment before the
migration ran. Nothing appears that was not already appearing; nothing disappears. An unapproved
photograph (photo 21 among them) stays unapproved and stays off the site.

The Phase 0 report proposed `show_in_feed = approved_for_publication`. **That was wrong**, and
this is the correction. It gives the same gallery today and a broken one tomorrow: every
currently unapproved photograph would be left with the feed flag off, so approving it later would
put it nowhere. The round trip an editor relies on — untick approval, tick it again, the
photograph comes back — would be broken for exactly the photographs nobody has looked at yet.

## Rolling back

`migrate core 0022` drops both columns.

**Safe** for anything that predates the migration: both values are derivable again, and
`core 0023` → `core 0022` → `core 0023` returns such a row to where it started.

**Lossy, and not recoverable by re-applying**, for anything created after it:

| What is lost | What a reversal does | Why it matters |
|---|---|---|
| `show_in_feed = False` on an approved photo | The distinction is gone, and on the old rule the photo is simply **published** | A photograph deliberately kept out of the feed **appears on the public gallery** |
| `archived_at` | Cleared | An archived photo that is still approved **reappears** |

Re-applying afterwards writes `show_in_feed = True` and `archived_at = NULL` into every row, so
those editorial choices are gone for good rather than hidden. `test_reversing_loses_the_distinction_and_republishes`
asserts the first of them, so this page cannot drift away from what the code does.

**Before reversing after real use:** take a database backup, and write down the affected rows
first — `core.visibility.state_of` names them:

```python
from core.models import FieldPhoto
from core.visibility import state_of
[(p.pk, state_of(p)) for p in FieldPhoto.objects.all()
 if state_of(p) in ("approved_not_listed", "archived")]
```

Nothing in this migration touches a file, a Wagtail image, a publication record or an
unpublication record, so a rollback never loses media or audit history.

## Replacing the file under a published photograph

### What was open

Publishing is guarded at every step. The bytes were not. A field photograph points at a Wagtail
image, Wagtail's image edit form includes the `file` field, and replacing the file replaces what
the public sees — with no approval, no record and no second look. `BaseImageForm.save` then
deletes the previous file from storage and drops every rendition, so there is nothing to roll
back to.

Who could reach it is the uncomfortable part. Wagtail's image permissions are
`CollectionOwnershipPermissionPolicy(..., owner_field_name="uploaded_by_user")`, and that policy
grants **change** on an instance to a user who holds only **add**, if they uploaded it. A Gallery
Editor holds `add` on the Field gallery collection — that is how they upload. So an editor could
upload a photograph, have a publisher approve it, and then swap the file underneath. PR #54 took
`core.change_fieldphoto` out of the editor role precisely so that "can an editor change published
content?" had a one-word answer. Through the image form, the answer was yes.

### Every path that reaches the file, checked

| Path | Reaches the file? | Why |
|---|---|---|
| `wagtailimages:edit` | **Yes** | `Image.admin_form_fields` includes `file` |
| `wagtailimages:edit_multiple` | No | `get_image_multi_form` excludes `file` |
| Image bulk actions | No | Only add-tags, add-to-collection, delete |
| `wagtailimages:delete` | n/a | Refused already by `FieldPhoto.image`'s `on_delete=PROTECT` |
| `wagtailimages:url_generator`, `preview`, `image_usage` | No | Read-only |
| Wagtail API | n/a | `wagtail.api` is not installed |
| `manage.py shell`, direct ORM | Yes | Needs server access; out of reach of a web control |

One web path, so one guard, placed on the form base that every view builds its form from
(`WAGTAILIMAGES_IMAGE_FORM_BASE`) rather than on a view.

### What is enforced now

`core/image_protection.py` refuses to replace the file of an image behind a **publicly visible**
photograph unless the user holds `core.approve_fieldphoto`.

Purely restrictive. Nobody gains an ability. An image behind nothing public, behind a photograph
that is not approved, behind one kept out of the feed, or behind an archived one, is edited
exactly as before — and every other field on the form (title, description, collection, tags,
focal point) is untouched in every case.

### What is deliberately **not** enforced, and needs a decision

A user who **does** hold `core.approve_fieldphoto` can still replace the file, and that still
leaves no publication record. Closing it means choosing what should happen instead, and every
option changes what the public sees as a side effect of an admin action — which is an editorial
workflow decision, not a bug fix. The options, for Omar:

| Option | Behaviour | For | Against |
|---|---|---|---|
| **A. Leave it** | A publisher may replace; no record | Publishers hold approval authority anyway | The live gallery changes with no audit trail |
| **B. Refuse for everyone** | Withdraw the photo first, then replace | Simplest rule, no surprises | Blocks a legitimate correction behind two extra steps |
| **C. Accept and withdraw** | The file is replaced and `approved_for_publication` is cleared, so the photo leaves the site until it is approved again | Fails closed; the new bytes are never live unapproved; matches "must not bypass approval" exactly | A photograph silently disappears from the site as a side effect of editing an image |

**Recommendation: C**, with the withdrawal written to the admin log and shown as a message on
the form. It is the only one of the three in which new bytes can never be public without someone
approving them, and the surprise it causes is in the safe direction. Not implemented: it is a
change to what the public sees, and P1 was scoped to make no such change.
