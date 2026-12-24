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

Photo 21 is **published** on the live site (confirmed by Omar through the Opal MCP connector),
and the backfill preserves that: approval is untouched and the feed flag is on, so it stays
exactly where it was.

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

### `core 0024` (the pending replacement columns)

`migrate core 0023` drops `pending_image`, `pending_image_set_at` and `pending_image_set_by`.
A replacement that had been attached but not yet applied is lost — which image was proposed,
when, and by whom. **Nothing public moves**, because a pending replacement was never public, and
no image file is deleted: the proposed image stays in Wagtail Images and can be attached again.

Replacements that were already *applied* are unaffected. The swap is an ordinary value in
`image`, and the Wagtail admin log entry recording it survives.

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

**The file behind an approved, unarchived field photograph is immutable, for everyone.** No
permission exempts an account — publishers and superusers are refused exactly as editors are.
Holding `core.approve_fieldphoto` means being trusted to decide what goes on the site; it does
not mean being able to change what is already on the site without that decision being made and
recorded.

Protection follows **approval**, not the gallery feed:

```
protected = approved_for_publication AND NOT archived
```

That is `core.visibility.AVAILABLE_FOR_PLACEMENT`, the same predicate an album will use to
decide whether it may show something. A photograph cleared for publication but deliberately kept
out of the feed is protected too — that is exactly the state an album asset will be in, and its
bytes are every bit as public.

**Archiving is the way out.** An archived photograph is on no page and in no album, so nothing
public depends on its bytes and they become editable again.

Two doors are guarded, not one. Blocking the file but letting the foreign key swing at a
different image would be the same hole with one more step in it:

| Door | Guard | Where |
|---|---|---|
| Replacing the image's file | `replacement.file_replacement_refusal` | `ProtectedImageForm.clean_file`, via `WAGTAILIMAGES_IMAGE_FORM_BASE` |
| Repointing a photo at another image | `replacement.image_change_refusal` | `FieldPhoto.clean` |

The second is judged on the row **as stored**, not as the form would leave it, so a save that
unticks approval and swings the image at once cannot let the second change ride on the first.

### How a published photograph is changed

1. **Upload the new photograph as a new image.** The approved file is never overwritten, so it
   is still there if the replacement turns out to be wrong.
2. **Attach it** under *Replacement image awaiting approval* (`pending_image`) on the field
   photo. Nothing public changes: the site still serves the approved image.
3. **Someone who may approve photographs applies it** — Field gallery → Photos → select →
   *Apply replacement image*, which shows a confirmation listing exactly what will change.
4. The swap happens under a row lock, the pending fields are cleared, and the Wagtail admin log
   records who applied it, when, and which image was replaced.

The replaced Wagtail image keeps its row, its file and its renditions. Nothing is deleted, so
the change can be undone by hand, and anything else still pointing at that image keeps working.

`apply_pending_replacement` is the only thing in the project that moves `pending_image` onto
`image`. It takes the row lock first, so two people applying at once resolve to one application
and one no-op rather than to two log entries and a lost update.

> **A PostgreSQL note worth keeping.** The lock is taken on the bare row, with no
> `select_related`. A locking `SELECT` across a join can fail to find the row at all once the
> transaction it waited for has updated it, because the re-check after the lock is released runs
> against the join rather than the single row — and `select_related` on a nullable foreign key
> produces an outer join, which PostgreSQL refuses to lock in the first place.
> `test_two_people_applying_at_once_replace_once` found this; it is not theoretical.

### What this costs

- Correcting a published photograph is three steps instead of one, and the second and third are
  done by different people when the editor is not a publisher. That is the point.
- Storage grows: the replaced image is kept rather than deleted. A field photograph is a few
  hundred kilobytes, and keeping the file someone approved is worth more than the space.
- An image behind no field photograph — brand artwork, page heroes — is completely unaffected.
