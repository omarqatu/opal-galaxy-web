# Who may do what with the gallery

Two groups, created and maintained by one command. The list lives in `core/permissions.py`;
`core/management/commands/gallery_permissions.py` makes the database match it.

| | Gallery editors | Gallery publishers |
|---|---|---|
| Get into the admin | yes | yes |
| Add an album under the gallery | yes | yes |
| Change an album | yes | yes |
| **Publish or unpublish an album** | **no** | yes |
| Delete an album | no | yes |
| Upload a photograph and write its text | yes | yes |
| **Approve a photograph** (`core.approve_fieldphoto`) | **no** | yes |
| **Change a photograph that is already published** | **no** | yes |
| **Delete a photograph** | **no** | **no** |
| **Edit or publish the gallery page itself** | **no** | **no** |
| Anything outside the gallery | no | no |

Deleting an album is a publisher's to do: Wagtail derives it from publish rights, and an album
is a placement, so removing one deletes no photograph. Nobody gets delete on the **gallery
page**, which is the parent of every album.

## Running it

```bash
python manage.py gallery_permissions
```

Dry run. It prints every row it would add or remove and writes nothing. A command that edits
permissions on a live site the moment it is run is a command somebody will run by accident, so
writing takes a second word:

```bash
python manage.py gallery_permissions --apply
```

It needs the gallery page and the Field gallery image collection to exist, and stops with a
message naming whichever is missing rather than guessing. `--gallery-slug` moves it if the
gallery is not at `gallery`.

## Idempotent in both directions

Running it twice changes nothing the second time. Running it after somebody has ticked an
extra box in Wagtail's Groups screen **narrows that group back**: a group named here is
defined here, not merely topped up. That is the point — a role that quietly grows is a role
nobody signed off on. Groups it does not name are never touched.

## Two things the rows alone do not buy

Granting a permission is not the same as granting an authority, and twice here they came
apart. Both gaps are closed in code, not in the list.

### A published photograph is frozen to an editor

`change_fieldphoto` sounds like "may edit the metadata". In this model it was closer to "may
publish". Only `approved_for_publication` and `show_in_feed` carry
`permission="core.approve_fieldphoto"` on their panels; the alt text a visitor's screen reader
reads, the caption, and `featured` / `show_on_homepage` / `home_order` / `sort_order` — which
decide **where on the site a photograph turns up** — did not. An editor could therefore put a
live photograph on the home page, or rewrite the words under it, with nobody approving. The
listing's bulk actions were the same gap twenty photographs at a time.

`core/photo_guard.py` closes it: a photograph that is **publicly visible** (approved and not
archived — the same predicate the albums use for eligibility and `core.replacement` uses to
freeze the file) may have its text and placement changed only by an account holding
`core.approve_fieldphoto`. A photograph that is not public is freely editable, because
preparing one is exactly the editor's job and nothing they do reaches a visitor.

Enforced in both write paths: `FieldPhoto.base_form_class` for the edit form, and `check_perm`
on the placement bulk actions. The form asks the **saved row**, not `self.instance`, which the
form has already written the new values onto — otherwise withdrawing approval and rewriting
the text in one save would be checked against the new state and allowed.

### Neither role may touch the gallery page itself

Wagtail page permissions cover the page they are attached to, not only its descendants. The
rows hang off the gallery page because that is how a permission reaches albums that do not
exist yet — and the same rows let both roles edit the gallery page, and a publisher publish or
delete it. Wagtail has no "descendants only" permission, so
`core.wagtail_hooks.gallery_roles_stay_in_the_gallery` draws the line on the way in, over
`before_edit_page`, `before_publish_page`, `before_unpublish_page` and `before_delete_page`,
so it holds for a POST and not only for the screen.

The hook only ever takes away what the gallery grant gave. Before refusing, it asks whether
the account could do **this action** to **this page** with the gallery groups' rows filtered
out — and it asks Wagtail's own `PagePermissionPolicy`, not a reimplementation, because the
policy already knows the two things that make the question subtle: a row grants its action
over the page it hangs off *and that page's descendants*, and an `add` row additionally
grants `change` over pages the account owns.

The first version asked a far cruder question: whether the account held *any* page permission
in *any* other group. A single row on an unrelated branch, of an unrelated kind, switched the
protection off completely. `IndependentAuthorityTests` pins the distinction:

| The account also holds | May it edit the gallery page? |
|---|---|
| `change_page` on an unrelated page | no |
| `change_page` on the home page (an ancestor) | yes |
| `change_page` on the gallery page itself | yes |
| `change_page` on one album (a descendant) | no — rights run down the tree, not up |
| `publish_page` on an ancestor | no — that is not `change` |
| nothing, and is in no gallery group | yes; the hook is not about them |

Each hook asks about its own action: `change` for editing, `publish` for publishing and
unpublishing, `delete` or `bulk_delete` for deletion.

## Why these rows and not others

**Publishing is the whole distinction.** An editor builds albums; nothing they do reaches a
visitor until a publisher says so. That is why the editor group gets `add_page` and
`change_page` on the gallery page but not `publish_page`.

**Nobody gets `delete` on the gallery page.** It is the parent of every album, so deleting it
takes all of them. `bulk_delete`, `lock` and `unlock` are withheld for the same reason, and
the withheld list is written down in `WITHHELD_PAGE_PERMISSIONS` so the omission reads as a
decision rather than an oversight.

**Nobody gets `delete_fieldphoto` or `delete_image`.** Deleting an asset is not curation: an
album elsewhere may be using it, and `GalleryAlbumItem.photo` is `PROTECT` precisely so that
cannot happen quietly. Removing a photograph from an album deletes nothing.

**Image rights are collection rights.** In Wagtail a right over images is a
`GroupCollectionPermission` row, not a Django model permission. Both groups get theirs on the
Field gallery collection alone, so product and brand images stay out of reach.

**Page rights hang off the gallery page.** Wagtail inherits page permissions down the tree, so
a row on the gallery page covers every album under it, including albums that do not exist yet.
It also covers the gallery page itself, which is why the hook above exists.

**Publishers get `core.approve_fieldphoto`.** This is not decoration and must not be dropped
from the list. The Site MCP tools are permission-based, not group-based:
`sitemcp.views.can_approve` is exactly this permission, so a publisher without it can sign in,
prepare a batch, and then be refused at `opal_gallery_publish`. And because this command
**narrows**, granting it by hand afterwards would be taken away again on the next run — which
is the failure mode `test_rerunning_the_command_does_not_strip_approval_from_publishers`
exists to catch. Editors do not get it; they hold `add_fieldphoto`, so `can_upload` is true
and the MCP upload tools work for them.

## Tests

`core/test_album_admin.py`. The `PermissionCommandTests` check which rows the command writes;
`RoleBehaviourTests` log in as a member of each group and check what those rows buy, because a
permission list that looks right and behaves differently is the failure worth catching.

`MCPCompatibilityTests` checks the roles against `can_upload` and `can_approve` directly,
rather than against the list of codenames, so the MCP contract is pinned to the predicate the
tools actually call. `PageAuthorityTests` checks the gallery page, and includes an account
with authority from a second group to show the hook has not taken that away.

One of those deserves a note. `test_an_editor_posting_publish_anyway_does_not_publish` posts
the publish button an editor cannot see. It posts a **complete and valid** album, and
`test_the_same_post_from_a_publisher_does_publish` sends the identical payload from the other
group and requires it to succeed. Without that control the first test would pass just as well
if the payload were rejected for some unrelated reason, and would be proving nothing.
