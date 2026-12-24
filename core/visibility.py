"""Who may see a field photograph, written down once.

Until now one boolean carried two different decisions at the same time.
``FieldPhoto.approved_for_publication`` meant *both*

* **may this photograph be shown to the public at all?** -- the privacy judgement, the one a
  person makes after checking that no identifiable face and no vehicle number plate is in the
  frame; and
* **should it appear as its own card in the gallery feed?** -- an editorial judgement about the
  shape of the gallery page.

While a photograph could only ever appear in one place, the two were indistinguishable and the
single boolean was a perfectly good answer. Albums end that: a photograph will belong to an album
without having a card of its own, and the two questions then have different answers for the same
row. ``approved_for_publication`` keeps the first meaning -- it is the gate on *any* public
appearance -- and :attr:`~core.models.FieldPhoto.show_in_feed` carries the second.

Three rules follow, and this module is the only place they are written:

``is_approved``
    Cleared for the public, somewhere. Nothing is shown to a visitor without this.

``is_publicly_visible``
    Has a card of its own in the gallery feed and on the home page. Approved **and** in the feed
    **and** not archived.

``is_available_for_placement``
    May be put inside something else -- an album, when albums exist. Approved and not archived,
    whatever the feed says.

Every predicate here has a queryset twin built from the same :class:`~django.db.models.Q`
objects, so a filter and an ``if`` can never drift apart. ``test_visibility`` asserts that for
each of the eight combinations of the three stored values the two agree; that test, not this
docstring, is what keeps them honest.

Nothing in this module writes. Deciding who may see a photograph and changing it are different
acts, and only the second needs a permission.
"""
from __future__ import annotations

from django.db.models import Q

#: Not archived. Archiving hides a photograph everywhere without deleting a single byte; it is
#: the reversible half of "take this down", and the only half this project offers over MCP.
NOT_ARCHIVED = Q(archived_at__isnull=True)

#: Cleared by a person for public display. The privacy gate, and the one that is never implied.
APPROVED = Q(approved_for_publication=True)

#: Wanted as a card of its own in the gallery feed.
IN_FEED = Q(show_in_feed=True)

#: A card of its own, on the gallery page and in the home page selection.
PUBLICLY_VISIBLE = APPROVED & IN_FEED & NOT_ARCHIVED

#: Usable inside an album. Deliberately indifferent to the feed: that is the whole point of the
#: split, and the reason an album may hold a photograph that has no card anywhere.
AVAILABLE_FOR_PLACEMENT = APPROVED & NOT_ARCHIVED


# ---------------------------------------------------------------- predicates
def is_archived(photo) -> bool:
    return photo.archived_at is not None


def is_approved(photo) -> bool:
    """Cleared by a person for public display. Says nothing about where it appears."""
    return bool(photo.approved_for_publication)


def is_publicly_visible(photo) -> bool:
    """Whether a visitor can find this photograph as an entry of its own."""
    return bool(photo.approved_for_publication) and bool(photo.show_in_feed) and not is_archived(photo)


def is_available_for_placement(photo) -> bool:
    """Whether this photograph may be shown inside something else, such as an album."""
    return bool(photo.approved_for_publication) and not is_archived(photo)


def state_of(photo) -> str:
    """One word for the photograph's public state, for admin columns and MCP summaries.

    The vocabulary is fixed and is the same in both places, so that a description read aloud in a
    conversation and a column read in the admin cannot describe the same row differently.
    """
    if is_archived(photo):
        return "archived"
    if not photo.approved_for_publication:
        return "not_approved"
    if photo.show_in_feed:
        return "published"
    return "approved_not_listed"


#: What each state means, in both languages, for the people who read it rather than the code.
STATE_LABELS = {
    "published": ("Published in the gallery", "منشورة في المعرض"),
    "approved_not_listed": ("Approved, not listed on its own", "معتمدة، دون بطاقة مستقلّة"),
    "not_approved": ("Not approved for publication", "غير معتمدة للنشر"),
    "archived": ("Archived", "مؤرشفة"),
}


# ---------------------------------------------------------------- querysets
def _photos():
    from .models import FieldPhoto
    return FieldPhoto.objects.all()


def feed_photos(queryset=None):
    """Every photograph with a card of its own. The gallery page, the home page and the category
    filter all start here, so that "what is on the site" has exactly one answer."""
    return (_photos() if queryset is None else queryset).filter(PUBLICLY_VISIBLE)


def placeable_photos(queryset=None):
    """Every photograph that may be shown inside an album. Unused until albums exist; defined
    here with the rest so the rule is written beside the one it is distinguished from."""
    return (_photos() if queryset is None else queryset).filter(AVAILABLE_FOR_PLACEMENT)


def archived_photos(queryset=None):
    return (_photos() if queryset is None else queryset).exclude(archived_at__isnull=True)


# ---------------------------------------------------------------- by image
def photos_for_image(image):
    """Every field photograph that uses this Wagtail image.

    One image can in principle carry more than one ``FieldPhoto``: the post_save signal makes at
    most one, but nothing stops a second being created by hand. The protection in
    ``core.image_protection`` asks this question of the image, not of a photograph, so it has to
    be a queryset rather than a single row.
    """
    from .models import FieldPhoto
    return FieldPhoto.objects.filter(image=image)


def visible_photos_for_image(image):
    """The photographs using this image that a visitor can currently see on their own."""
    return feed_photos(photos_for_image(image))


def image_is_public(image) -> bool:
    """Whether replacing this image's file would change what the public sees."""
    return visible_photos_for_image(image).exists()
