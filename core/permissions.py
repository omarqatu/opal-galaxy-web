"""Who may do what with the gallery.

Two roles, described once here so the management command and its tests read the same list.

**Gallery editor** builds albums and prepares photographs. They may add, change and delete
album pages under the gallery, and may upload and edit photographs. They may not publish:
nothing they do reaches a visitor until somebody else says so.

**Gallery publisher** is an editor who may also publish: album pages, and -- through
``core.approve_fieldphoto`` -- photographs themselves. That permission is not decoration. It
is what the Site MCP tools check (``sitemcp.views.can_approve``), so a publisher without it
can sign in, prepare a batch and then be refused at ``opal_gallery_publish``; it is what the
panels on ``approved_for_publication`` and ``show_in_feed`` require; and it is what
``core.photo_guard`` asks before letting anyone change a live photograph.

Neither role is given anything outside the gallery. In particular neither may edit the gallery
page itself, because that page is the parent whose other children -- and whose own content --
are nothing to do with albums; and no role is given ``delete`` on the gallery page, which
would take every album with it.
"""
from dataclasses import dataclass, field

#: The groups this command manages. Anything else in Wagtail's Groups list is left alone.
EDITOR = "Gallery editors"
PUBLISHER = "Gallery publishers"


@dataclass(frozen=True)
class Role:
    """One group, and exactly what it may do."""
    name: str
    #: Wagtail page permissions on the gallery page, which cascade to the albums beneath it.
    page_permissions: tuple
    #: Permissions on the Field gallery image collection.
    collection_permissions: tuple
    #: Django model permissions, as ``(app_label, codename)``.
    model_permissions: tuple
    description: str = ""


#: Editing an album means editing a page; the album pages live under the gallery page, and
#: Wagtail's page permissions are inherited down the tree, so the rows are attached there.
ROLES = (
    Role(
        name=EDITOR,
        page_permissions=("add", "change"),
        collection_permissions=("add_image", "change_image"),
        model_permissions=(
            ("core", "add_fieldphoto"), ("core", "change_fieldphoto"),
            ("core", "view_fieldphoto"),
            ("core", "view_gallerycategory"),
            ("wagtailadmin", "access_admin"),
        ),
        description=("Builds albums and prepares photographs. Cannot publish, and cannot "
                     "change a photograph that is already published."),
    ),
    Role(
        name=PUBLISHER,
        page_permissions=("add", "change", "publish"),
        collection_permissions=("add_image", "change_image"),
        model_permissions=(
            ("core", "add_fieldphoto"), ("core", "change_fieldphoto"),
            ("core", "view_fieldphoto"),
            # Approval. Without it this role cannot approve a photograph in Wagtail and the
            # MCP publish and unpublish tools refuse it, because sitemcp.views.can_approve is
            # exactly this permission. A publisher who cannot publish is not a publisher.
            ("core", "approve_fieldphoto"),
            ("core", "view_gallerycategory"),
            ("wagtailadmin", "access_admin"),
        ),
        description="An editor who may also publish albums and approve photographs.",
    ),
)

#: Page permissions nobody gets from this command, written down so the omission reads as a
#: decision rather than an oversight. ``delete`` on the gallery page would take every album
#: under it; ``bulk_delete`` would do the same a page at a time without a confirmation per page.
WITHHELD_PAGE_PERMISSIONS = ("delete", "bulk_delete", "lock", "unlock")


def role(name):
    for each in ROLES:
        if each.name == name:
            return each
    raise KeyError(name)


#: Model permissions that must never be in the editor's list. Written down because the damage
#: is silent: ``approve_fieldphoto`` would let an editor publish a photograph from the Wagtail
#: panel and from the MCP tools in one go, and nothing about the admin would look different.
NEVER_FOR_EDITORS = ("approve_fieldphoto", "delete_fieldphoto", "delete_image")

#: Page types the gallery roles may edit. Their page permissions are attached to the gallery
#: page because Wagtail inherits them downwards, and a row on a page covers that page too --
#: so without this the roles could edit, and a publisher could publish, the gallery page
#: itself. ``core.wagtail_hooks.gallery_roles_stay_in_the_gallery`` enforces it.
EDITABLE_PAGE_TYPES = ("core.GalleryAlbumPage",)
