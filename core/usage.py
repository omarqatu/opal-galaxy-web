"""Where a field photograph is used, and what would notice if it went away.

A central media library is only safe to work in if "may I take this down?" has a visible answer.
Without one, the honest options are to never delete anything or to delete and find out. This
module is the answer: given a photograph it lists every place that currently shows it or points
at it, in both languages, with a link where there is one to link to.

Three kinds of thing are listed, and they are not the same kind of thing:

**Placements** are where a visitor sees the photograph. In this phase there are two -- its own
card in the gallery feed, and the home page selection -- and ``PLACEMENT_SOURCES`` is a list so
that albums become a third by appending one function, not by editing this one.

**References** are other records that point at the underlying Wagtail image: a page hero, say.
They are found through Wagtail's own reference index rather than by guessing at field names, so
a reference added by a future model is listed without this module knowing about it.

**Provenance** is where the photograph came from and what has been done to it -- the upload
batch, the publication record, any unpublication records. It is not usage, and conflating the
two would make an audit trail look like a reason not to delete something.

Nothing here writes, and nothing here decides anything. ``is_referenced`` is a fact about the
database; whether that fact should stop a deletion is a question for the caller and, in the end,
for ``on_delete=PROTECT``.
"""
from __future__ import annotations

from django.urls import reverse

from . import visibility


# ---------------------------------------------------------------- placements
def _feed_placement(photo):
    """Its own card on the gallery page."""
    if not visibility.is_in_feed(photo):
        return None
    from .models import ContentPage
    page = ContentPage.objects.live().filter(kind="gallery").first()
    url = f"{page.url}#gallery" if page and page.url else ""
    return {
        "kind": "gallery_feed",
        "label_en": "Gallery page, as its own entry",
        "label_ar": "صفحة المعرض، كبطاقة مستقلّة",
        "live": True,
        "url": url,
    }


def _homepage_placement(photo):
    """One of the home page's gallery slots -- and only if it actually made the cut."""
    if not (visibility.is_in_feed(photo) and photo.show_on_homepage):
        return None
    from .models import HomePage
    home = HomePage.objects.live().first()
    if home is None:
        return None
    # show_on_homepage is a request, not a guarantee: the home page takes the first eight.
    # Saying "on the home page" about the ninth would be wrong in the one direction that
    # matters, so the real selection is what is asked.
    if photo.pk not in {p.pk for p in home.home_gallery()}:
        return None
    return {
        "kind": "homepage",
        "label_en": "Home page gallery",
        "label_ar": "معرض الصفحة الرئيسية",
        "live": True,
        "url": f"{home.url}#projects" if home.url else "",
    }


def _album_placements(photo):
    """Every published album showing this photograph. One entry per album."""
    from .visibility import albums_showing
    return [{
        "kind": "album",
        "label_en": f"Album: {album.title_en or album.title}",
        "label_ar": f"ألبوم: {album.title_ar or album.title_en or album.title}",
        "live": True,
        "url": album.url or "",
    } for album in albums_showing(photo).order_by("path")]


#: Every function that can report a placement. Each returns one entry or a list of them.
PLACEMENT_SOURCES = [_feed_placement, _homepage_placement, _album_placements]


def placements(photo) -> list[dict]:
    """Every place a visitor currently sees this photograph."""
    found = []
    for source in PLACEMENT_SOURCES:
        entry = source(photo)
        if not entry:
            continue
        found.extend(entry) if isinstance(entry, list) else found.append(entry)
    return found


# ---------------------------------------------------------------- references to the image
def image_references(photo, limit: int = 20) -> list[dict]:
    """Other records pointing at the same Wagtail image, from Wagtail's reference index.

    The index is Wagtail's own and is kept up to date by Wagtail, so a field added later is
    covered without this code being told about it. Field photographs are filtered out: this
    photograph pointing at its own image is not a reference worth reporting, and another
    FieldPhoto on the same file is already a placement question answered above.
    """
    from wagtail.models import ReferenceIndex
    from .models import FieldPhoto

    out = []
    try:
        usage = ReferenceIndex.get_references_to(photo.image).group_by_source_object()
    except Exception:  # noqa: BLE001 -- an admin panel must never take the edit page down
        return out
    for source, _references in usage:
        if isinstance(source, FieldPhoto):
            continue
        url = ""
        for attribute in ("get_url", "url"):
            value = getattr(source, attribute, None)
            try:
                url = value() if callable(value) else (value or "")
            except Exception:  # noqa: BLE001
                url = ""
            if url:
                break
        out.append({
            "kind": "image_reference",
            "label_en": f"{source._meta.verbose_name}: {source}",
            "label_ar": f"{source._meta.verbose_name}: {source}",
            "live": bool(getattr(source, "live", True)),
            "url": url,
        })
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- provenance
def provenance(photo) -> list[dict]:
    """Where this photograph came from and what has been done to it. Not usage."""
    out = []
    try:
        from sitemcp.models import PublicationRecord, UnpublicationRecord
    except Exception:  # noqa: BLE001
        return out
    # Both record models already order newest first, so first() is the latest.
    published = PublicationRecord.objects.filter(photo=photo).first()
    if published is not None:
        when = published.approved_at
        out.append({
            "kind": "publication_record",
            "label_en": f"Published {when:%Y-%m-%d %H:%M} via {published.channel}",
            "label_ar": f"نُشرت في {when:%Y-%m-%d %H:%M} عبر {published.channel}",
            "live": False,
            "url": "",
        })
    withdrawn = UnpublicationRecord.objects.filter(photo=photo).count()
    if withdrawn:
        out.append({
            "kind": "unpublication_records",
            "label_en": f"Taken off the gallery {withdrawn} time(s)",
            "label_ar": f"أُزيلت من المعرض {withdrawn} مرّة",
            "live": False,
            "url": "",
        })
    return out


# ---------------------------------------------------------------- the whole answer
def summary(photo) -> dict:
    """Everything the admin panel and a future MCP tool need, in one shape.

    ``is_referenced`` answers the question that matters before a deletion, and it counts
    placements and references only. Provenance never holds a photograph back: an audit record of
    something that happened is not a reason to keep the file.
    """
    found_placements = placements(photo)
    found_references = image_references(photo)
    state = visibility.state_of(photo)
    label_en, label_ar = visibility.STATE_LABELS[state]
    return {
        "photo_id": photo.pk,
        "state": state,
        "state_label_en": label_en,
        "state_label_ar": label_ar,
        "approved_for_publication": bool(photo.approved_for_publication),
        "show_in_feed": bool(photo.show_in_feed),
        "archived": visibility.is_archived(photo),
        "in_feed": visibility.is_in_feed(photo),
        "publicly_visible": visibility.is_visible_anywhere(photo),
        "available_for_placement": visibility.is_available_for_placement(photo),
        "placements": found_placements,
        "references": found_references,
        "provenance": provenance(photo),
        "is_referenced": bool(found_placements or found_references),
        "placement_count": len(found_placements),
        "reference_count": len(found_references),
    }


def image_summary(image) -> dict:
    """The same question asked of a Wagtail image rather than of one photograph.

    This is what the image-replacement protection reads: replacing a file changes every
    photograph that uses it at once, so the question has to be asked of the file.
    """
    photos = list(visibility.photos_for_image(image).select_related("category"))
    visible = [p for p in photos if visibility.is_in_feed(p)]
    return {
        "image_id": image.pk,
        "photos": photos,
        "visible_photos": visible,
        "is_public": bool(visible),
        "edit_urls": [reverse("wagtailsnippets_core_fieldphoto:edit", args=[p.pk]) for p in photos],
    }
