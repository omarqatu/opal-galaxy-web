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

    The photographs are loaded **in one go** when they are not already cached. Reading
    ``item.photo`` one item at a time is a query each, and with its image and that image's
    renditions behind it an album of thirty cost over a hundred queries to render -- which the
    service-level tests could not see, because they never touched ``item.photo``. A listing
    prefetches further up and lands here with everything cached, so nothing is fetched twice.
    """
    items = list(album.items.all())
    _load_photos(items)
    return [item for item in items
            if item.photo_id and visibility.is_available_for_placement(item.photo)]


def _load_photos(items) -> None:
    """Populate ``item.photo`` for every item that has not had it loaded already.

    Two queries at most -- the photographs with their images, and those images' renditions --
    whatever the number of items, and none at all when a caller prefetched them.
    """
    from .models import FieldPhoto
    wanted = [item.photo_id for item in items
              if item.photo_id and "photo" not in item._state.fields_cache]
    if not wanted:
        return
    photos = (FieldPhoto.objects.filter(pk__in=set(wanted))
              .select_related("image", "category")
              .prefetch_related("image__renditions").in_bulk())
    for item in items:
        if item.photo_id and "photo" not in item._state.fields_cache:
            found = photos.get(item.photo_id)
            if found is not None:
                item._state.fields_cache["photo"] = found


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
@dataclass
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
    #: Set by whoever lays the cards out, not by whoever builds them: the first one or two of a
    #: listing lead the grid, and which those are depends on the page being rendered.
    is_lead: bool = False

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
    from django.db.models import Count, Prefetch, Q
    from .models import GalleryAlbumItem
    from .visibility import public_albums

    eligible = Q(items__photo__approved_for_publication=True,
                 items__photo__archived_at__isnull=True)
    # The cover of every album on the page, fetched with the albums rather than one album at a
    # time. Without this each card costs its own items query, its own photograph, its own image
    # and its own renditions, and a page of twelve albums ran to a hundred and sixty queries.
    covers = (GalleryAlbumItem.objects.select_related("photo", "photo__image")
              .prefetch_related("photo__image__renditions").order_by("sort_order", "pk"))
    queryset = public_albums().select_related("category").annotate(
        eligible_count=Count("items", filter=eligible, distinct=True)).prefetch_related(
        Prefetch("items", queryset=covers))
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset.filter(eligible_count__gt=0)


def _photo_queryset(category=None):
    from .visibility import feed_photos
    queryset = feed_photos().select_related("image", "category").prefetch_related("image__renditions")
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset


def _photo_index_queryset(category=None):
    """The same photographs, without the joins: an index row needs five columns, not an image."""
    from .visibility import feed_photos
    queryset = feed_photos()
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset


def _album_index_queryset(category=None):
    """The same albums, **without** the count annotation or the cover prefetches.

    A union demands the same columns on both sides, and an aggregate annotation survives into
    the SELECT even when ``values_list`` names other columns. The count is wanted for a card,
    not for an index row, and it is fetched later for the page's albums alone.
    """
    from .visibility import public_albums
    queryset = public_albums()
    if category is not None:
        queryset = queryset.filter(category=category)
    return queryset


def card_index(*, category=None, kinds=("album", "photo"), on_homepage=False):
    """Every entry a listing would show, as ``(kind, pk, …)`` rows the database can order.

    An index and not the things themselves, so that a page can be taken **in SQL** --
    ``LIMIT 24`` for the feed, ``LIMIT 8`` for the home page -- instead of by loading every
    album and every photograph on the site and throwing all but a screenful away. The gallery
    has always paginated in the database and has a test that says so; building cards first and
    slicing afterwards quietly ended that, which is the kind of regression that does not show
    until the gallery is big.

    With ``on_homepage`` the rows are narrowed to the cards asking for a home page slot and
    ordered by ``home_order`` -- in the database, for the same reason.

    The ordering is the one the photograph feed has always used: a manual number first, lowest
    first, then newest. It is applied across both kinds, so a card does not jump position
    because of what kind it is, and ``card_kind`` is the last tie-breaker -- an album and a
    photograph can hold the same primary key, since they are different tables, and without it
    two cards that agree on everything else would be in whatever order the database felt like,
    which can differ between one page of a listing and the next.
    """
    from django.db.models import Case, DateTimeField, F, IntegerField, Value, When
    from django.db.models.functions import Coalesce

    def indexed(queryset, kind, created_field):
        if on_homepage:
            queryset = queryset.filter(show_on_homepage=True)
        # order_by() with nothing in it clears the model's default ordering. It has to go:
        # with DISTINCT in play -- and pages carry both a default ordering and a distinct --
        # PostgreSQL requires the ordering columns in the SELECT, so Django adds them, and the
        # two sides of the union end up with different column counts. The union does its own
        # ordering at the end, so nothing is lost.
        return queryset.order_by().annotate(
            card_kind=Value(kind),
            # Nulls last, expressed as a sort column so that a union can order on it: a plain
            # nulls_last cannot survive being wrapped in the union's subquery.
            unordered=Case(When(sort_order__isnull=True, then=Value(1)), default=Value(0),
                           output_field=IntegerField()),
            order_value=Coalesce(F("sort_order"), Value(0), output_field=IntegerField()),
            created_at=Coalesce(F(created_field), Value(None), output_field=DateTimeField()),
        ).values_list("card_kind", "pk", "unordered", "order_value", "created_at",
                      "home_order", named=True)

    parts = []
    if "album" in kinds and visibility.albums_enabled():
        parts.append(indexed(_album_index_queryset(category), "album", "first_published_at"))
    if "photo" in kinds:
        parts.append(indexed(_photo_index_queryset(category), "photo", "created"))
    if not parts:
        from .models import FieldPhoto
        return FieldPhoto.objects.none().values_list("pk", named=True)
    combined = parts[0] if len(parts) == 1 else parts[0].union(*parts[1:], all=True)
    order = ("home_order",) if on_homepage else ()
    return combined.order_by(*order, "unordered", "order_value", "-created_at", "-pk",
                             "card_kind")


def cards_for(rows) -> list[Card]:
    """Turn one page of index rows into cards, two bulk fetches and no more.

    The rows come back in the order the database put them in, and that order is kept: the
    albums and the photographs are fetched by id and then put back where they belong.
    """
    rows = list(rows)
    album_ids = [r[1] for r in rows if r[0] == "album"]
    photo_ids = [r[1] for r in rows if r[0] == "photo"]
    albums_by_id, photos_by_id = {}, {}
    if album_ids:
        albums_by_id = {a.pk: a for a in _album_queryset().filter(pk__in=album_ids)}
    if photo_ids:
        photos_by_id = {p.pk: p for p in _photo_queryset().filter(pk__in=photo_ids)}
    cards = []
    for kind, pk, *_ in rows:
        if kind == "album" and pk in albums_by_id:
            album = albums_by_id[pk]
            cards.append(album_card(album, count=album.eligible_count))
        elif kind == "photo" and pk in photos_by_id:
            cards.append(photo_card(photos_by_id[pk]))
    return cards


def gallery_cards(*, category=None, kinds=("album", "photo")) -> list[Card]:
    """Every card the feed would show. For a listing use :func:`card_index` and paginate it."""
    return cards_for(card_index(category=category, kinds=kinds))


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

    Narrowed, ordered and limited **in the database**, so eight cards cost eight rows however
    many entries ask for a slot. It used to build every card in the gallery and keep the first
    eight, which worked and read the whole site to do it.

    One implementation, used by the home page itself, by anything that works out what an
    unpublication would do to the home page, and by previews. Three readings of this would
    drift, and the first symptom would be a summary telling somebody a slot frees up when it
    does not.
    """
    from .models import HomePage
    if limit is None:
        limit = HomePage.HOME_GALLERY_LIMIT
    chosen = cards_for(card_index(on_homepage=True)[:limit])
    for index, card in enumerate(chosen):
        card.is_lead = index < 2        # the home page's first two lead, as they always have
    return chosen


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
