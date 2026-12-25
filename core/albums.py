"""What an album is made of, and how the gallery is assembled from albums and photographs.

Transport-free on purpose. Nothing here knows about HTTP, the Wagtail admin or MCP: every
function takes model instances and returns model instances or :class:`Card` records. The public
templates, the admin, a future MCP tool and a future REST endpoint all call the same functions,
so "what is on the gallery" cannot come out differently depending on who asked.

The rules about *who may see* an album or a photograph are not here -- they are in
:mod:`core.visibility`, which is the one place they are written. This module arranges what that
module says is visible.

Two shapes of question, and they need different code
-----------------------------------------------------

**Listings** run over the database: the feed, the home page, the sitemap. They take querysets and
must not go near N+1, so they annotate and prefetch.

**One album** may be a live page or a page restored from a revision. A revision's items exist in
memory and not in any table, so a queryset would see the wrong thing -- or nothing. Every
single-album function therefore works in Python over ``album.items.all()``, which modelcluster
answers from memory for a revision and from the database for a live page. That is what makes
preview show the draft rather than what is published.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import visibility


# ---------------------------------------------------------------- one album
def eligible_items(album) -> list:
    """The album's items whose photograph may be shown, in display order.

    Works for a live page and for one restored from a revision, so a preview shows the draft.
    """
    items = album.items.all()
    return [item for item in items
            if item.photo_id and visibility.is_available_for_placement(item.photo)]


def eligible_photos(album) -> list:
    return [item.photo for item in eligible_items(album)]


def cover_item(album):
    """The item whose photograph fronts this album, or None.

    One source of truth: the ``is_cover`` flag on the item itself. There is no second field on
    the album pointing at a chosen item, and the reason is not tidiness -- a foreign key cannot
    point at an inline item that has not been saved yet, which is the state every item is in
    while an editor is building an album, and it would dangle the moment that item is removed.
    A flag on the child travels inside the revision, survives reordering, disappears with the
    item it belongs to, and needs no cleanup.

    The resolution is deterministic even if two items were somehow flagged -- the first in
    display order wins -- so a listing and a detail page can never disagree about the cover.
    """
    chosen = [item for item in eligible_items(album) if item.is_cover]
    if chosen:
        return chosen[0]
    remaining = eligible_items(album)
    return remaining[0] if remaining else None


def cover_photo(album):
    item = cover_item(album)
    return item.photo if item else None


def photo_count(album) -> int:
    """Eligible photographs in this album. Counted in Python so a preview counts its draft."""
    return len(eligible_items(album))


# ---------------------------------------------------------------- cards
@dataclass(frozen=True)
class Card:
    """One entry in the gallery feed or the home page selection.

    ``kind`` is ``"album"`` or ``"photo"`` and the two are never interchangeable: an album id and
    a photograph id are different numbers in different tables, and code that forgets which it is
    holding will look up the wrong row without erroring. Every consumer reads ``kind`` first.
    """
    kind: str
    pk: int
    obj: object
    sort_order: object
    created: object
    featured: bool
    category_id: object
    home_order: int
    photo_count: int = 0

    @property
    def is_album(self) -> bool:
        return self.kind == "album"


def album_card(album, count=None) -> Card:
    return Card(
        kind="album", pk=album.pk, obj=album,
        sort_order=album.sort_order, created=album.first_published_at or album.latest_revision_created_at,
        featured=album.featured, category_id=album.category_id,
        home_order=album.home_order,
        photo_count=photo_count(album) if count is None else count,
    )


def photo_card(photo) -> Card:
    return Card(
        kind="photo", pk=photo.pk, obj=photo,
        sort_order=photo.sort_order, created=photo.created,
        featured=photo.featured, category_id=photo.category_id,
        home_order=photo.home_order, photo_count=0,
    )


# ---------------------------------------------------------------- listings
def _album_queryset(category=None):
    """Public albums, with their eligible photograph count annotated rather than stored.

    A stored count would be a second source of truth needing invalidation on every operation
    that changes a photograph's visibility -- approval, withdrawal, archiving, replacement,
    removal from an album -- and getting one of those wrong shows a visitor "12 photographs"
    over an album holding three. One annotation costs one join on a page of two dozen rows.
    """
    from django.db.models import Count, Q
    from .visibility import AVAILABLE_FOR_PLACEMENT, public_albums

    eligible = Q(items__photo__approved_for_publication=True,
                 items__photo__archived_at__isnull=True)
    queryset = public_albums().select_related("category").annotate(
        eligible_count=Count("items", filter=eligible, distinct=True))
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset.filter(eligible_count__gt=0)


def _photo_queryset(category=None):
    from .visibility import feed_photos
    queryset = feed_photos().select_related("image", "category").prefetch_related("image__renditions")
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset


def gallery_cards(*, category=None, kinds=("album", "photo")) -> list[Card]:
    """Every card the gallery feed would show, newest-style ordering, albums and photographs.

    Two queries plus renditions, whatever the mix. The ordering is the one the photograph feed
    has always used -- a manual number first, lowest first, then newest -- applied across both
    kinds so that a card does not jump position because of what kind it is.
    """
    cards: list[Card] = []
    if "album" in kinds and visibility.albums_enabled():
        cards += [album_card(album, count=album.eligible_count)
                  for album in _album_queryset(category)]
    if "photo" in kinds:
        cards += [photo_card(photo) for photo in _photo_queryset(category)]
    return sort_cards(cards)


def sort_cards(cards) -> list[Card]:
    """Manual order first (lowest first), then newest. The feed's rule, applied to both kinds."""
    def key(card):
        manual = card.sort_order
        return (0 if manual is not None else 1,
                manual if manual is not None else 0,
                -(card.created.timestamp() if card.created else 0),
                -card.pk)
    return sorted(cards, key=key)


def homepage_cards(limit=None) -> list[Card]:
    """The home page's gallery selection: albums and photographs competing for the same slots.

    One implementation, used by the home page itself, by anything that works out what an
    unpublication would do to the home page, and by previews. Three readings of this would drift,
    and the first symptom would be a summary telling somebody a slot frees up when it does not.
    """
    from .models import HomePage
    if limit is None:
        limit = HomePage.HOME_GALLERY_LIMIT
    cards = [card for card in gallery_cards() if card.obj.show_on_homepage]
    cards.sort(key=lambda card: (card.home_order,
                                 0 if card.sort_order is not None else 1,
                                 card.sort_order if card.sort_order is not None else 0,
                                 -(card.created.timestamp() if card.created else 0),
                                 -card.pk))
    return cards[:limit]


# ---------------------------------------------------------------- placements
def placements_for_photo(photo) -> list[dict]:
    """Every public placement of one photograph: its own card, and each album showing it.

    The shape the unpublication summary and the "Where used" panel both read, so that what an
    assistant says out loud and what the admin shows are the same list.
    """
    from .visibility import albums_showing, is_in_feed
    found = []
    if is_in_feed(photo):
        found.append({"kind": "gallery_feed", "id": None,
                      "title_en": "Gallery page, as its own entry",
                      "title_ar": "صفحة المعرض، كبطاقة مستقلّة", "url": ""})
    for album in albums_showing(photo).order_by("path"):
        found.append({"kind": "album", "id": album.pk,
                      "title_en": album.title_en or album.title,
                      "title_ar": album.title_ar or album.title_en or album.title,
                      "url": album.url or ""})
    return found
