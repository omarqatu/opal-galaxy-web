"""Who may do what with the gallery.

Two roles, described once here so the management command and its tests read the same list.

**Gallery editor** builds albums and prepares photographs. They may add, change and delete
album pages under the gallery, and may upload and edit photographs. They may not publish:
nothing they do reaches a visitor until somebody else says so.

**Gallery publisher** is an editor who may also publish and unpublish album pages.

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
        description="Builds albums and prepares photographs. Cannot publish.",
    ),
    Role(
        name=PUBLISHER,
        page_permissions=("add", "change", "publish"),
        collection_permissions=("add_image", "change_image"),
        model_permissions=(
            ("core", "add_fieldphoto"), ("core", "change_fieldphoto"),
            ("core", "view_fieldphoto"),
            ("core", "view_gallerycategory"),
            ("wagtailadmin", "access_admin"),
        ),
        description="An editor who may also publish and unpublish albums.",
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
