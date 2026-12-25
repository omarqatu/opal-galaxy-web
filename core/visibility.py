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


def is_in_feed(photo) -> bool:
    """Whether a visitor finds this photograph as an **entry of its own** in the gallery feed.

    Named for what it means. It used to be called ``is_publicly_visible``, and while the feed was
    the only public placement there was, the two were the same thing. Albums end that: a
    photograph with no card of its own is still public if a published album shows it, so a
    predicate called "publicly visible" that answers *no* about a photograph on the site would be
    exactly the kind of near-miss that goes unnoticed. :func:`is_visible_anywhere` is that
    question; this one is only about the feed.
    """
    return bool(photo.approved_for_publication) and bool(photo.show_in_feed) and not is_archived(photo)


def is_available_for_placement(photo) -> bool:
    """Whether this photograph may be shown inside something else, such as an album."""
    return bool(photo.approved_for_publication) and not is_archived(photo)


def is_visible_anywhere(photo) -> bool:
    """Whether a visitor can see this photograph **at all**: its own card, or inside an album.

    The question every "is this on the site?" answer should be built on, and the one the
    unpublication tools have to ask before they tell somebody a photograph is not published.
    """
    if is_in_feed(photo):
        return True
    return albums_showing(photo).exists()


def is_on_homepage(photo) -> bool:
    """Whether this photograph is actually in the home page's selection right now.

    ``show_on_homepage`` is a request, not a guarantee: the home page takes a fixed number of
    cards, and since albums share those slots a photograph can be marked for the home page and
    not be on it. Only the selection itself can answer, so that is what is asked.
    """
    from .albums import homepage_cards
    return any(card.kind == "photo" and card.pk == photo.pk for card in homepage_cards())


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


# ---------------------------------------------------------------- albums
def albums_enabled() -> bool:
    """The feature flag. Off by default: with it off nothing about albums is public, and every
    predicate below answers as it did before albums existed."""
    from django.conf import settings
    return bool(getattr(settings, "OPAL_GALLERY_ALBUMS_ENABLED", False))


def public_albums(queryset=None):
    """Albums a visitor can actually open and see something in.

    Every one of these conditions has been got wrong by somebody at some point, so each is
    named rather than assumed:

    * the **feature is on** -- with the flag off there are no public albums at all;
    * the page is **live** -- a draft, or one that was unpublished, is not public;
    * the page is **not behind a view restriction** -- Wagtail's ``public()`` excludes pages
      under a password or login restriction, on the page itself or on any ancestor;
    * it has **at least one eligible photograph** -- an album whose last photograph was
      withdrawn stays live and keeps its URL, but it is in no listing and shows nothing.
    """
    from .models import GalleryAlbumPage
    if not albums_enabled():
        return GalleryAlbumPage.objects.none()
    base = GalleryAlbumPage.objects.all() if queryset is None else queryset
    return (base.live().public()
            .filter(items__photo__in=placeable_photos()).distinct())


def is_album_public(album) -> bool:
    """The same rule asked of one album, including one restored from a revision.

    A revision's items live in memory rather than in the table, so this counts them in Python
    instead of querying -- which is also what makes it right for a preview.
    """
    from .albums import eligible_items
    if not albums_enabled():
        return False
    if not (getattr(album, "live", False) and album.pk):
        return False
    if album.get_view_restrictions():
        return False
    return bool(eligible_items(album))


def _through(relation, condition):
    """The same condition, asked across a relation: ``approved`` becomes ``photo__approved``.

    Derived rather than written out a second time. Two hand-copied versions of one rule are
    two rules the day somebody edits one of them, and this one decides what the public can
    see. The assertion is the price of deriving it: if ``AVAILABLE_FOR_PLACEMENT`` ever grows
    an OR or a nested Q, this stops rather than silently prefixing something it has not
    understood.
    """
    assert condition.connector == Q.AND and not condition.negated, condition
    pairs = []
    for child in condition.children:
        assert isinstance(child, tuple) and len(child) == 2, child
        pairs.append((f"{relation}__{child[0]}", child[1]))
    return Q(*pairs)


#: ``AVAILABLE_FOR_PLACEMENT`` as seen from a ``GalleryAlbumItem``, so the one rule can be
#: asked of the item rows directly instead of a query per photograph.
AVAILABLE_FOR_PLACEMENT_ON_PHOTO = _through("photo", AVAILABLE_FOR_PLACEMENT)


def albums_showing(photo):
    """Every public album that is actually showing **this** photograph. One album named once.

    The photograph's own eligibility is checked first, and it is not a shortcut. Asking only
    ``public_albums().filter(items__photo=photo)`` joins twice over: once for "this album has
    some eligible photograph" and once for "this album lists this photograph" -- which both
    hold for a withdrawn photograph sitting in an album that still has others. It would report
    a photograph nobody can see as publicly placed, and that is the one direction this must
    never be wrong in.
    """
    from .models import GalleryAlbumPage
    if not is_available_for_placement(photo):
        return GalleryAlbumPage.objects.none()
    return public_albums().filter(items__photo=photo).distinct()


def albums_showing_many(photo_pks):
    """``{photo_pk: [album, ...]}`` for many photographs in one query.

    ``albums_showing`` answers for one, which is a query per photograph when something is
    listing a page of them. Same rule, same two conditions -- the photograph's own
    eligibility and the album being public -- asked once.
    """
    from .models import GalleryAlbumItem
    wanted = list(photo_pks)
    if not wanted:
        return {}
    found = {}
    items = (GalleryAlbumItem.objects
             .filter(AVAILABLE_FOR_PLACEMENT_ON_PHOTO, photo_id__in=wanted,
                     album__in=public_albums())
             .select_related("album")
             .only("photo_id", "album__id", "album__title_en", "album__title_ar"))
    for item in items:
        albums = found.setdefault(item.photo_id, [])
        # One album named once, however many times it lists the photograph.
        if not any(album.pk == item.album_id for album in albums):
            albums.append(item.album)
    return found


def publicly_visible_photos():
    """Every photograph a visitor can see anywhere: its own card, or inside a published album.

    One row per photograph however many albums hold it.
    """
    from .models import FieldPhoto
    inside_albums = FieldPhoto.objects.filter(
        AVAILABLE_FOR_PLACEMENT, album_items__album__in=public_albums())
    return (feed_photos() | inside_albums).distinct()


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


#: The name this predicate had before albums made it ambiguous. Kept pointing at the feed
#: question, which is what every existing caller meant by it, so that nothing changes meaning
#: by accident; new code should say which question it is asking.
is_publicly_visible = is_in_feed


def image_is_public(image) -> bool:
    """Whether replacing this image's file would change what the public sees."""
    return visible_photos_for_image(image).exists()
