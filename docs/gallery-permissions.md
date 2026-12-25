# Who may do what with the gallery

Two groups, created and maintained by one command. The list lives in `core/permissions.py`;
`core/management/commands/gallery_permissions.py` makes the database match it.

| | Gallery editors | Gallery publishers |
|---|---|---|
| Get into the admin | yes | yes |
| Add an album under the gallery | yes | yes |
| Change an album | yes | yes |
| **Publish or unpublish an album** | **no** | yes |
| Upload and edit photographs | yes | yes |
| **Delete a photograph** | **no** | **no** |
| **Delete the gallery page** | **no** | **no** |
| Anything outside the gallery | no | no |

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

## Tests

`core/test_album_admin.py`. The `PermissionCommandTests` check which rows the command writes;
`RoleBehaviourTests` log in as a member of each group and check what those rows buy, because a
permission list that looks right and behaves differently is the failure worth catching.

One of those deserves a note. `test_an_editor_posting_publish_anyway_does_not_publish` posts
the publish button an editor cannot see. It posts a **complete and valid** album, and
`test_the_same_post_from_a_publisher_does_publish` sends the identical payload from the other
group and requires it to succeed. Without that control the first test would pass just as well
if the payload were rejected for some unrelated reason, and would be proving nothing.
