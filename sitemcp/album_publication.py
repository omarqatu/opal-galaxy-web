"""Publishing and unpublishing a whole album over MCP: prepare, then execute.

The same shape as photograph publication and unpublication, and for the same reasons. A
preparation works out exactly what would happen, writes it down, changes nothing, and returns a
short-lived id with a summary meant to be read aloud. An execution takes that id and nothing that
could widen it, re-checks every binding under locks, and either does all of it or none of it.

What is different about an album is how far one decision reaches, and that is what this module
is mostly about:

* **Publishing an album can approve photographs.** An album uploaded today is full of
  photographs nobody has approved, and a visitor sees none of them until somebody who may
  approve photographs does. That approval is part of this publication only when the person
  names it -- ``approve_photo_ids``, or ``approve_all_unapproved`` -- and the summary says, per
  photograph, what approving it does **everywhere**: a photograph is one asset, so approving it
  for this album also shows it in every other published album that holds it, and gives it a
  card of its own in the gallery if it is marked for one. Nothing is approved silently.

* **Effects are measured, not predicted.** The publication is applied inside a transaction --
  the approvals, the album's fields, its photographs, ``live`` -- the shared gallery selection
  is asked what the site looks like, and the transaction is rolled back by raising out of it.
  ``atomic`` opens a real transaction in autocommit and a savepoint inside one, so a summary
  can never commit what it describes; :mod:`sitemcp.unpublication` learnt that the hard way and
  this module copies the fix, not the bug.

* **A confirmation is bound to its effects.** The request stores the revision being published,
  the live revision, the photographs to approve and an ``impact`` hash over every material fact
  in the summary. Execution recomputes the hash under the album's lock and the photographs'
  locks; a different answer refuses the request, cancels it, and changes nothing.

* **Wagtail does the publishing.** ``Revision.publish`` and ``Page.unpublish``, with the account
  as the acting user and Wagtail's own permission checks, logs, signals and revision history.
  This module adds the approvals and the binding around them; it does not reimplement a
  lifecycle Wagtail already has.

Unpublishing an album takes its page off the site. It does not unapprove a single photograph,
remove one from any other album, take away anyone's gallery card or delete anything, and both the
summary and the result say so.
"""
from __future__ import annotations

import hashlib
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core import visibility

from . import albums
from .albums import (AlbumConflict, AlbumDisabled, AlbumError, AlbumNotFound,
                     AlbumPermissionRefused)
from .models import AlbumPublicationRequest, PhotoBatchItem, PublicationRecord

#: Recorded on every MCP album publication and unpublication, meaning exactly what it says.
APPROVAL_MECHANISM = "mcp_client_mediated_confirmation"

#: The most photographs one publication may approve. A person cannot meaningfully confirm more
#: from a summary read aloud; a bigger album is approved in more than one publication.
MAX_APPROVALS = 100

#: Shortest acceptable alt text, matching the batch rules a photograph is published under.
MINIMUM_ALT = 10


class SelectionChanged(AlbumError):
    """Something material moved between the summary and the execution; nothing was done."""


# ---------------------------------------------------------------- gates
def _publication_flag() -> bool:
    from .publication import publication_enabled
    return publication_enabled()


def _unpublication_flag() -> bool:
    from .unpublication import unpublication_enabled
    return unpublication_enabled()


def _lifetime():
    from .publication import request_lifetime
    return request_lifetime()


def _require_publication_gates():
    albums.require_enabled()
    if not _publication_flag():
        raise AlbumDisabled(
            "Publishing through MCP is switched off on this site "
            "(OPAL_MCP_PUBLICATION_ENABLED). A publisher can publish the album in the Wagtail "
            "admin.")
    if not visibility.albums_enabled():
        raise AlbumDisabled(
            "Albums are switched off for visitors on this site (OPAL_GALLERY_ALBUMS_ENABLED), so "
            "a published album would not be seen by anybody until that changes -- and would "
            "then appear without anyone being asked again. Publishing albums through MCP is "
            "refused until albums are switched on; the draft is kept.")


def _require_unpublication_gates():
    albums.require_enabled()
    if not _unpublication_flag():
        raise AlbumDisabled(
            "Unpublishing through MCP is switched off on this site "
            "(OPAL_MCP_UNPUBLICATION_ENABLED). A publisher can unpublish the album in the "
            "Wagtail admin.")


def _scheduled(album) -> bool:
    """Whether Wagtail holds a publication time for this album anywhere it keeps one.

    Not the page row alone: saving a draft writes ``go_live_at`` only into the revision, and
    scheduling a live page's draft records it on the revision (``approved_go_live_at``) and leaves
    the row as it was. Publishing such a draft only re-schedules it -- while any approvals in the
    same call would take effect at once -- and Wagtail's unpublish clears every schedule.
    """
    now = timezone.now()
    if album.go_live_at and album.go_live_at > now:
        return True
    if album.revisions.filter(approved_go_live_at__isnull=False).exists():
        return True
    if album.has_unpublished_changes and album.latest_revision_id:
        from django.utils.dateparse import parse_datetime
        raw = (album.latest_revision.content or {}).get("go_live_at")
        when = parse_datetime(raw) if isinstance(raw, str) else None
        if when is not None and timezone.is_naive(when):
            when = timezone.make_aware(when)
        if when is not None and when > now:
            return True
    return False


def _require_not_blocked(user, album, *, unpublishing=False):
    # First: Wagtail also locks a page that has a scheduled revision, and "locked" or "cannot
    # unpublish" would hide the reason that matters.
    if _scheduled(album):
        if unpublishing:
            raise AlbumError(
                "This album has a scheduled publication set in the Wagtail admin, and "
                "unpublishing would silently cancel it. Clear or change the schedule there "
                "first. Nothing was changed.")
        raise AlbumError(
            "This album has a scheduled publication time set in the Wagtail admin. Clear or "
            "change it there; publishing here would only re-schedule it. Nothing was changed.")
    lock = album.get_lock()
    if lock is not None and lock.for_user(user):
        raise AlbumError("This album is locked in the Wagtail admin. Nothing was changed.")
    if album.workflow_in_progress:
        raise AlbumError(
            "This album is in a moderation workflow in the Wagtail admin. It is published or "
            "rejected there, not through MCP. Nothing was changed.")


def _require_publisher(user, album, *, approving: bool):
    from .views import can_approve
    if not album.permissions_for_user(user).can_publish():
        raise AlbumPermissionRefused(
            "This account cannot publish albums. It needs Wagtail's publish permission on the "
            "gallery (the Gallery publishers group).")
    if approving and not can_approve(user):
        raise AlbumPermissionRefused(
            "Approving photographs needs the 'approve field photos' permission "
            "(core.approve_fieldphoto).")


def _require_unpublisher(user, album):
    if not album.permissions_for_user(user).can_unpublish():
        raise AlbumPermissionRefused(
            "This account cannot unpublish albums. It needs Wagtail's publish permission on the "
            "gallery (the Gallery publishers group).")


def confirmation_reference(record: AlbumPublicationRequest) -> str:
    """Derived from the operation as well as the id, so one can never stand in for the other."""
    return hashlib.sha256(
        f"album-{record.operation}:{record.uuid}:{record.created.isoformat()}".encode()
    ).hexdigest()[:12]


def _hash(facts) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------- measuring
def _public_state(watch_ids) -> dict:
    """What the site shows, in the shapes a summary needs: home page cards, every public
    album's count and cover, and where each watched photograph can be seen."""
    from core.albums import homepage_cards
    from core.models import FieldPhoto

    from .unpublication import _album_state
    cards = [(card.kind, card.pk) for card in homepage_cards()]
    photos = FieldPhoto.objects.in_bulk(sorted(set(watch_ids))) if watch_ids else {}
    showing = visibility.albums_showing_many(list(photos))
    exposure = {pk: {"in_feed": visibility.is_in_feed(photo),
                     "public_album_ids": sorted({a.pk for a in showing.get(pk, [])})}
                for pk, photo in photos.items()}
    return {"cards": cards, "albums": _album_state(), "exposure": exposure}


class _Rollback(Exception):
    pass


def _simulate(apply, watch_ids) -> tuple[dict, dict]:
    """The site before and after ``apply``, measured inside a transaction that is undone.

    Raising out of ``atomic`` is what undoes it, in autocommit and inside an outer transaction
    alike. ``transaction.savepoint()`` would not: it returns None in autocommit and rolling
    back to None does nothing, so the change would commit. Tested both ways.
    """
    before = _public_state(watch_ids)
    after = None
    try:
        with transaction.atomic():
            apply()
            after = _public_state(watch_ids)
            raise _Rollback
    except _Rollback:
        pass
    return before, after


def _rows_for_publication(album, draft, members, approve_ids):
    """Write, in place, what publishing the draft would leave in the tables. Simulation only."""
    from core.models import FieldPhoto, GalleryAlbumItem, GalleryAlbumPage
    from wagtail.models import Page

    def apply():
        if approve_ids:
            FieldPhoto.objects.filter(pk__in=approve_ids).update(approved_for_publication=True)
        Page.objects.filter(pk=album.pk).update(
            live=True, first_published_at=album.first_published_at or timezone.now())
        GalleryAlbumPage.objects.filter(pk=album.pk).update(
            title_en=draft.title_en, title_ar=draft.title_ar, category_id=draft.category_id,
            featured=draft.featured, show_on_homepage=draft.show_on_homepage,
            home_order=draft.home_order, sort_order=draft.sort_order)
        # A plain DELETE, not the ORM's: the ORM fires Wagtail's reference-index signal once
        # per row, a savepoint and two queries for every photograph, to maintain an index
        # this transaction is about to roll back anyway.
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM "{GalleryAlbumItem._meta.db_table}" WHERE album_id = %s',
                           [album.pk])
        seen, rows = set(), []
        for order, member in enumerate(members):
            if member.photo_id in seen:
                continue
            seen.add(member.photo_id)
            rows.append(GalleryAlbumItem(album_id=album.pk, photo_id=member.photo_id,
                                         is_cover=member.is_cover, sort_order=order))
        GalleryAlbumItem.objects.bulk_create(rows)
    return apply


def _rows_for_unpublication(album):
    from wagtail.models import Page

    def apply():
        Page.objects.filter(pk=album.pk).update(live=False)
    return apply


def _card_changes(before, after, album_pk) -> dict:
    now, then = before["cards"], after["cards"]
    return {
        "album_on_homepage_now": ("album", album_pk) in now,
        "album_on_homepage_after": ("album", album_pk) in then,
        "removed_from_homepage": [{"kind": k, "id": i} for k, i in now
                                  if (k, i) not in set(then) and (k, i) != ("album", album_pk)],
        "added_to_homepage": [{"kind": k, "id": i} for k, i in then
                              if (k, i) not in set(now) and (k, i) != ("album", album_pk)],
        "homepage_count_now": len(now),
        "homepage_count_after": len(then),
    }


def _other_albums_changed(before, after, album_pk) -> list[dict]:
    changed = []
    for album_id in sorted(set(before["albums"]) | set(after["albums"])):
        if album_id == album_pk:
            continue
        was, will = before["albums"].get(album_id), after["albums"].get(album_id)
        was_key = (was or {}).get("count", 0), (was or {}).get("cover_photo_id")
        will_key = (will or {}).get("count", 0), (will or {}).get("cover_photo_id")
        if was_key != will_key:
            named = will or was
            changed.append({"album_id": album_id, "title_en": named["title_en"],
                            "title_ar": named["title_ar"],
                            "photo_count_now": was_key[0], "photo_count_after": will_key[0],
                            "cover_photo_id_now": was_key[1],
                            "cover_photo_id_after": will_key[1],
                            "becomes_public": not was and bool(will),
                            "stops_being_public": bool(was) and not will})
    return changed


# ---------------------------------------------------------------- text a photograph needs
def text_problems(photo) -> list[str]:
    """What stops a photograph being approved through MCP: alt text in both languages.

    The same standard the batch path publishes under, minus the titles -- an album shows its
    photographs by their alt text, and the admin's upload into an album asks for nothing more.
    The Arabic must actually be Arabic: otherwise the English is pasted across and the site
    claims to be bilingual when it is not.
    """
    from .models import _has_arabic
    problems = []
    english = (photo.alt_en or "").strip()
    arabic = (photo.alt_ar or "").strip()
    if len(english) < MINIMUM_ALT:
        problems.append("English alt text is missing or too short.")
    if len(arabic) < MINIMUM_ALT:
        problems.append("Arabic alt text is missing or too short.")
    elif not _has_arabic(arabic):
        problems.append("Arabic alt text contains no Arabic.")
    return problems


# ---------------------------------------------------------------- publication: the facts
def _publication_facts(user, album, *, approve_ids) -> dict:
    """Everything a publication would do, measured. Used by prepare and again by execute."""
    draft, members = albums.draft_view(album)
    if not members:
        raise AlbumError("This album has no photographs, so there is nothing to publish. Add "
                         "some first.")
    photos = albums._photos_by_id([m.photo_id for m in members])
    missing = [m.photo_id for m in members if m.photo_id not in photos]
    archived = [pk for pk, p in photos.items() if visibility.is_archived(p)]
    unapproved = [m.photo_id for m in members if m.photo_id in photos
                  and not photos[m.photo_id].approved_for_publication
                  and not visibility.is_archived(photos[m.photo_id])]
    approving = sorted(set(approve_ids))
    stray = [pk for pk in approving if pk not in set(unapproved)]
    if stray:
        raise AlbumError(
            f"approve_photo_ids names {', '.join(map(str, stray))}, which "
            + ("are" if len(stray) > 1 else "is")
            + " not an unapproved photograph in this album's draft. Only photographs in the "
              "album that are waiting for approval can be approved here.")
    incomplete = {pk: text_problems(photos[pk]) for pk in approving if text_problems(photos[pk])}
    if incomplete:
        raise AlbumError(
            "These photographs cannot be approved until their text is written: "
            + "; ".join(f"{pk}: {' '.join(p)}" for pk, p in incomplete.items())
            + " Write it in the Field gallery admin (or, for a new upload, describe it before "
              "placing it), then prepare again.")

    eligible_after = {pk for pk, p in photos.items()
                      if not visibility.is_archived(p)
                      and (p.approved_for_publication or pk in set(approving))}
    shown = [m.photo_id for m in members if m.photo_id in eligible_after]
    if not shown:
        raise AlbumError(
            "None of this album's photographs would be shown: none is approved"
            + (" and none was named for approval" if unapproved else "")
            + ". Name the ones the person has looked at and agreed to in approve_photo_ids.")
    cover_after = albums.resolve_cover(members, eligible_after)

    before, after = _simulate(_rows_for_publication(album, draft, members, approving),
                              [m.photo_id for m in members])
    cards = _card_changes(before, after, album.pk)
    others = _other_albums_changed(before, after, album.pk)
    exposure = {}
    for pk in approving:
        was = before["exposure"].get(pk, {})
        will = after["exposure"].get(pk, {})
        exposure[pk] = {
            "gains_feed_card": bool(will.get("in_feed")) and not was.get("in_feed"),
            "other_public_albums_after": [a for a in will.get("public_album_ids", [])
                                          if a != album.pk],
        }

    live = albums.live_members(album)
    diff = albums._diff(live, members) if album.live else {
        "added_photo_ids": [m.photo_id for m in members], "removed_photo_ids": [],
        "reordered": False, "cover_choice_changed": False, "any_change": True}
    setting_changes = {}
    if album.live:
        for name in ("title_en", "title_ar", "category_id", "featured", "show_on_homepage",
                     "home_order", "sort_order"):
            if getattr(album, name) != getattr(draft, name):
                setting_changes[name.replace("_id", "")] = {
                    "now": getattr(album, name), "after": getattr(draft, name)}

    facts = {
        "album_id": album.pk,
        "revision_id": album.latest_revision_id,
        "live_revision_id": album.live_revision_id,
        "members": [(m.photo_id, m.is_cover, photos[m.photo_id].fingerprint()
                     if m.photo_id in photos else None) for m in members],
        "approving": approving,
        "shown_after": shown,
        "cover_after": cover_after,
        "cards": cards,
        "exposure": {str(k): v for k, v in exposure.items()},
        "others": others,
        "settings": {k: [str(v["now"]), str(v["after"])] for k, v in setting_changes.items()},
    }
    return {
        "facts": facts, "draft": draft, "members": members, "photos": photos,
        "missing": missing, "archived": archived,
        "unapproved_left_out": [pk for pk in unapproved if pk not in set(approving)],
        "approving": approving, "eligible_after": eligible_after, "shown": shown,
        "cover_after": cover_after, "cards": cards, "others": others, "exposure": exposure,
        "diff": diff, "setting_changes": setting_changes,
    }


def _named(photos, pk) -> dict:
    photo = photos.get(pk)
    return {"photo_id": pk,
            "title_en": (photo.title_en or "") if photo else "",
            "title_ar": (photo.title_ar or "") if photo else "",
            "alt_en": (photo.alt_en or "") if photo else ""}


def prepare_publication(user, album_id, *, album_version, approve_photo_ids=None,
                        approve_all_unapproved=False, oauth_client=None):
    """Work out exactly what publishing this album's draft would do. Changes nothing."""
    _require_publication_gates()
    if approve_photo_ids is not None and not isinstance(approve_photo_ids, (list, tuple)):
        raise AlbumError("approve_photo_ids must be a list of photo_id values.")
    if approve_photo_ids and approve_all_unapproved:
        raise AlbumError("Give approve_photo_ids or approve_all_unapproved, not both.")
    with transaction.atomic():
        # Locked first, like every writer: the simulation below updates photographs, and taking
        # them before the album would invert the order an execution uses (album, then photos).
        album = albums.get_album(user, album_id, for_update=True)
        given = str(album_version or "").strip()
        if given != albums.version_of(album):
            raise AlbumConflict(
                f"The album has changed since you read it (you have {given or 'nothing'}, it is "
                f"now {albums.version_of(album)}). Read it again with opal_gallery_get_album and "
                "show the person the album as it is now before preparing.",
                albums.version_of(album))
        if album.live and not album.has_unpublished_changes and not (
                approve_photo_ids or approve_all_unapproved):
            raise AlbumError("This album is published and has no unpublished changes, so there "
                             "is nothing to publish.")
        if approve_all_unapproved:
            members = albums.draft_members(album)
            photos = albums._photos_by_id([m.photo_id for m in members])
            approving = [m.photo_id for m in members if m.photo_id in photos
                         and not photos[m.photo_id].approved_for_publication
                         and not visibility.is_archived(photos[m.photo_id])]
        else:
            approving = [albums._positive_int("photo_id", p) for p in (approve_photo_ids or [])]
        if len(set(approving)) > MAX_APPROVALS:
            raise AlbumError(f"At most {MAX_APPROVALS} photographs can be approved in one "
                             "publication. Approve them in groups.")
        _require_publisher(user, album, approving=bool(approving))
        _require_not_blocked(user, album)
        measured = _publication_facts(user, album, approve_ids=approving)
        record = AlbumPublicationRequest.objects.create(
            operation=AlbumPublicationRequest.PUBLISH, user=user, oauth_client=oauth_client,
            album=album, album_pk=album.pk, expires=timezone.now() + _lifetime(),
            revision_id=album.latest_revision_id, live_revision_id=album.live_revision_id,
            approve_photo_ids=measured["approving"], impact=_hash(measured["facts"]))
        summary = _publication_summary(record, album, measured)
        record.summary = {k: v for k, v in summary.items() if k != "human_summary"}
        record.save(update_fields=["summary"])
    return record, summary


def _publication_summary(record, album, measured) -> dict:
    photos, draft = measured["photos"], measured["draft"]
    approving = measured["approving"]
    to_approve = []
    for pk in approving:
        effect = measured["exposure"][pk]
        to_approve.append({**_named(photos, pk),
                           "also_gets_its_own_gallery_card": effect["gains_feed_card"],
                           "also_shown_in_published_albums": effect["other_public_albums_after"]})
    cards = measured["cards"]
    summary = {
        "album_publication_request_id": str(record.uuid),
        "confirmation_reference": confirmation_reference(record),
        "operation": "publish_album",
        "expires_at": record.expires.isoformat(),
        "expires_in_seconds": max(0, int((record.expires - timezone.now()).total_seconds())),
        "album_id": album.pk,
        "title_en": draft.title_en or "",
        "title_ar": draft.title_ar or "",
        "revision_id": record.revision_id,
        "live_revision_id": record.live_revision_id,
        "first_publication": not album.live,
        "photo_count": len(measured["members"]),
        "shown_count_after": len(measured["shown"]),
        "to_approve": to_approve,
        "unapproved_left_out": [_named(photos, pk) for pk in measured["unapproved_left_out"]],
        "unavailable": ([{**_named(photos, pk), "reason": "archived"}
                         for pk in measured["archived"]]
                        + [{"photo_id": pk, "reason": "no longer exists"}
                           for pk in measured["missing"]]),
        "cover_after": _named(photos, measured["cover_after"]) if measured["cover_after"] else None,
        "changes_compared_with_live": measured["diff"],
        "setting_changes": {k: {"now": str(v["now"]), "after": str(v["after"])}
                            for k, v in measured["setting_changes"].items()},
        "gallery_effect": {
            "album_card_in_gallery_after": True,
            "category": _category_slug(draft.category_id),
        },
        "homepage_effect": cards,
        "other_albums_affected": measured["others"],
        "shared_media_note": (
            "A photograph is one asset. Approving it here shows it wherever it is placed: in "
            "every published album that holds it, and as its own gallery card if it is marked for "
            "one. Each photograph to approve says exactly where."),
        "nothing_changed_yet": True,
    }
    summary["human_summary"] = _publication_text(summary)
    return summary


def _category_slug(category_id) -> str:
    from core.models import GalleryCategory
    if not category_id:
        return ""
    return GalleryCategory.objects.filter(pk=category_id).values_list("slug", flat=True).first() \
        or ""


def _title(entry) -> str:
    return entry.get("title_en") or entry.get("title_ar") or entry.get("alt_en") or \
        f"photograph {entry['photo_id']}"


def _publication_text(summary) -> str:
    title = summary["title_en"] or summary["title_ar"]
    lines = [("Publish" if summary["first_publication"] else "Publish the changes to")
             + f" the album \"{title}\" (album {summary['album_id']}, revision "
             f"{summary['revision_id']}).",
             f"Visitors will see {summary['shown_count_after']} of its "
             f"{summary['photo_count']} photograph(s)."]
    if summary["to_approve"]:
        lines.append(f"{len(summary['to_approve'])} photograph(s) will be APPROVED for "
                     "publication as part of this:")
        for entry in summary["to_approve"][:20]:
            extra = []
            if entry["also_gets_its_own_gallery_card"]:
                extra.append("will ALSO get its own card in the gallery")
            if entry["also_shown_in_published_albums"]:
                extra.append("will ALSO appear in published album(s) "
                             + ", ".join(map(str, entry["also_shown_in_published_albums"])))
            lines.append(f"  - {entry['photo_id']}: {_title(entry)}"
                         + (f" ({'; '.join(extra)})" if extra else ""))
    if summary["unapproved_left_out"]:
        lines.append(f"{len(summary['unapproved_left_out'])} unapproved photograph(s) stay in the "
                     "draft and will NOT be shown.")
    if summary["unavailable"]:
        lines.append(f"{len(summary['unavailable'])} photograph(s) cannot be shown (archived or "
                     "gone).")
    if summary["cover_after"]:
        lines.append(f"Cover: {summary['cover_after']['photo_id']} "
                     f"({_title(summary['cover_after'])}).")
    diff = summary["changes_compared_with_live"]
    if not summary["first_publication"]:
        lines.append(f"Compared with what is live: {len(diff['added_photo_ids'])} added, "
                     f"{len(diff['removed_photo_ids'])} removed"
                     + (", order changed" if diff["reordered"] else "")
                     + (", cover choice changed" if diff["cover_choice_changed"] else "") + ".")
    if summary["setting_changes"]:
        lines.append("Settings changing: " + ", ".join(sorted(summary["setting_changes"])) + ".")
    home = summary["homepage_effect"]
    if home["album_on_homepage_after"] and not home["album_on_homepage_now"]:
        lines.append("The album will take a place on the home page.")
    if home["removed_from_homepage"]:
        lines.append(f"{len(home['removed_from_homepage'])} card(s) will drop off the home page "
                     "to make room.")
    for other in summary["other_albums_affected"][:10]:
        lines.append(f"  ! Another album, \"{other['title_en'] or other['title_ar']}\", changes "
                     f"too: {other['photo_count_now']} -> {other['photo_count_after']} "
                     "photograph(s) shown.")
    lines.append("Nothing has changed yet. Read this back to the person, ask them plainly "
                 "whether to publish, and call opal_gallery_publish_album only if they say yes.")
    return "\n".join(lines)


# ---------------------------------------------------------------- unpublication: the facts
def _unpublication_facts(user, album) -> dict:
    if not album.live:
        raise AlbumError("This album is not published, so there is nothing to unpublish.")
    live = albums.live_members(album)
    photos = albums._photos_by_id([m.photo_id for m in live])
    before, after = _simulate(_rows_for_unpublication(album), [m.photo_id for m in live])
    cards = _card_changes(before, after, album.pk)
    others = _other_albums_changed(before, after, album.pk)
    leaving, staying = [], []
    for member in live:
        pk = member.photo_id
        if pk not in photos or not visibility.is_available_for_placement(photos[pk]):
            continue
        will = after["exposure"].get(pk, {})
        if will.get("in_feed") or will.get("public_album_ids"):
            staying.append(pk)
        else:
            leaving.append(pk)
    facts = {
        "album_id": album.pk,
        "live_revision_id": album.live_revision_id,
        "members": [(m.photo_id, photos[m.photo_id].fingerprint() if m.photo_id in photos
                     else None) for m in live],
        "leaving": leaving, "staying": staying,
        "cards": cards, "others": others,
        "public_now": visibility.is_album_public(album),
    }
    return {"facts": facts, "photos": photos, "live": live, "leaving": leaving,
            "staying": staying, "cards": cards, "others": others,
            "exposure_after": after["exposure"]}


def prepare_unpublication(user, album_id, *, oauth_client=None):
    """Work out exactly what taking this album off the site would do. Changes nothing."""
    _require_unpublication_gates()
    with transaction.atomic():
        album = albums.get_album(user, album_id, for_update=True)
        _require_not_blocked(user, album, unpublishing=True)
        _require_unpublisher(user, album)
        measured = _unpublication_facts(user, album)
        record = AlbumPublicationRequest.objects.create(
            operation=AlbumPublicationRequest.UNPUBLISH, user=user, oauth_client=oauth_client,
            album=album, album_pk=album.pk, expires=timezone.now() + _lifetime(),
            revision_id=album.latest_revision_id, live_revision_id=album.live_revision_id,
            impact=_hash(measured["facts"]))
        summary = _unpublication_summary(record, album, measured)
        record.summary = {k: v for k, v in summary.items() if k != "human_summary"}
        record.save(update_fields=["summary"])
    return record, summary


def _unpublication_summary(record, album, measured) -> dict:
    photos = measured["photos"]
    staying = []
    for pk in measured["staying"]:
        where = measured["exposure_after"].get(pk, {})
        staying.append({**_named(photos, pk), "keeps_own_gallery_card": bool(where.get("in_feed")),
                        "still_in_published_albums": where.get("public_album_ids", [])})
    summary = {
        "album_unpublication_request_id": str(record.uuid),
        "confirmation_reference": confirmation_reference(record),
        "operation": "unpublish_album",
        "expires_at": record.expires.isoformat(),
        "expires_in_seconds": max(0, int((record.expires - timezone.now()).total_seconds())),
        "album_id": album.pk,
        "title_en": album.title_en or "",
        "title_ar": album.title_ar or "",
        "live_revision_id": record.live_revision_id,
        "public_now": measured["facts"]["public_now"],
        "photo_count": len(measured["live"]),
        "photos_leaving_the_site": [_named(photos, pk) for pk in measured["leaving"]],
        "photos_still_visible_elsewhere": staying,
        "homepage_effect": measured["cards"],
        "other_albums_affected": measured["others"],
        "preserved": ["the album page, its title and settings", "its photographs and their order",
                      "its cover choice", "its revision history and any unpublished draft",
                      "every photograph's approval, text and file",
                      "every other album and every photograph's own gallery card"],
        "is_deletion": False,
        "nothing_changed_yet": True,
    }
    summary["human_summary"] = _unpublication_text(summary)
    return summary


def _unpublication_text(summary) -> str:
    title = summary["title_en"] or summary["title_ar"]
    lines = [f"Take the album \"{title}\" (album {summary['album_id']}) off the website."]
    if not summary["public_now"]:
        lines.append("It is published but not currently visible to visitors (it shows nothing, "
                     "or albums are switched off), so visitors will notice no change.")
    lines.append(f"{len(summary['photos_leaving_the_site'])} photograph(s) are shown nowhere else "
                 "and will no longer be visible on the site.")
    if summary["photos_still_visible_elsewhere"]:
        lines.append(f"{len(summary['photos_still_visible_elsewhere'])} photograph(s) stay visible "
                     "elsewhere (their own gallery card or another published album).")
    home = summary["homepage_effect"]
    if home["album_on_homepage_now"]:
        lines.append("The album is on the home page now and will come off it"
                     + (f"; {len(home['added_to_homepage'])} card(s) waiting will move up."
                        if home["added_to_homepage"] else "."))
    lines.append("Nothing is deleted and no photograph is unapproved: the album keeps its "
                 "photographs, order, cover and history, and can be published again later.")
    lines.append("Nothing has changed yet. Read this back to the person, ask them plainly whether "
                 "to unpublish the album, and call opal_gallery_unpublish_album only if they say "
                 "yes.")
    return "\n".join(lines)


# ---------------------------------------------------------------- execution
def _find(user, request_id, operation, confirmation_reference_given, oauth_client):
    label = "publication" if operation == AlbumPublicationRequest.PUBLISH else "unpublication"
    tool = ("opal_gallery_prepare_album_publication" if label == "publication"
            else "opal_gallery_prepare_album_unpublication")
    try:
        record = AlbumPublicationRequest.objects.get(uuid=str(request_id).strip())
    except (AlbumPublicationRequest.DoesNotExist, ValidationError, ValueError, TypeError):
        record = None
    # Somebody else's request, another operation's request and no request at all read the same.
    if record is None or record.user_id != user.pk or record.operation != operation:
        raise AlbumError(f"No album {label} request {request_id}. Prepare one with {tool}.")
    # Strict both ways: a request prepared without a connection is not executable from one, and
    # one whose connection has since been deleted (SET_NULL) is not executable from any other.
    if record.oauth_client_id != getattr(oauth_client, "pk", None):
        raise AlbumError(f"This album {label} request was prepared by a different connection. "
                         "Prepare a new one from this connection.")
    if confirmation_reference(record) != (confirmation_reference_given or "").strip():
        raise AlbumError(f"The confirmation reference does not match this album {label} request. "
                         f"Use the confirmation_reference that {tool} returned.")
    return record


def _run(record, apply):
    """Claim, apply and record the result in ONE transaction, under the request's row lock.

    So a request is never used up by work that did not happen: any failure -- a refusal, a
    database error, a dead process -- rolls the claim back with the work. A second execution
    at the same moment waits on the lock and then replays the first one's result. A refusal
    (AlbumError) additionally cancels the request, afterwards and on its own, because what it
    described is no longer what would happen.
    """
    try:
        with transaction.atomic():
            locked = AlbumPublicationRequest.objects.select_for_update(of=("self",)).get(
                pk=record.pk)
            if locked.state == AlbumPublicationRequest.CONSUMED and locked.result:
                return {**locked.result, "idempotent_replay": True}
            usable, reason = locked.usable()
            if not usable:
                raise AlbumError(str(reason))
            result = apply(locked)
            locked.state = AlbumPublicationRequest.CONSUMED
            locked.consumed_at = timezone.now()
            locked.result = result
            locked.save(update_fields=["state", "consumed_at", "result"])
            return result
    except AlbumError:
        AlbumPublicationRequest.objects.filter(
            pk=record.pk, state=AlbumPublicationRequest.PENDING).update(
            state=AlbumPublicationRequest.CANCELLED)
        raise


def _stale(reason) -> SelectionChanged:
    return SelectionChanged(
        "Nothing was changed on the website. " + reason + " Prepare a new request, show the "
        "person the new summary and ask them again.")


def execute_publication(user, request_id, *, confirmation_reference_given="", oauth_client=None):
    """Publish exactly what a prepared request described, or nothing."""
    _require_publication_gates()
    record = _find(user, request_id, AlbumPublicationRequest.PUBLISH,
                   confirmation_reference_given, oauth_client)
    return _run(record, lambda claimed: _apply_publication(user, claimed, oauth_client))


@transaction.atomic
def _apply_publication(user, record, oauth_client) -> dict:
    from core.models import FieldPhoto
    try:
        album = albums.get_album(user, record.album_pk, for_update=True)
    except AlbumNotFound:
        raise _stale("The album no longer exists or this account can no longer see it.") from None
    approving = sorted(int(pk) for pk in record.approve_photo_ids)
    _require_publisher(user, album, approving=bool(approving))
    _require_not_blocked(user, album)
    if (album.latest_revision_id != record.revision_id
            or album.live_revision_id != record.live_revision_id):
        raise _stale("The album was edited, published or unpublished after the summary was "
                     "prepared.")
    members = albums.draft_members(album)
    # Photographs locked in ascending order, after the album: the one order every writer uses.
    wanted = sorted({m.photo_id for m in members} | set(approving))
    list(FieldPhoto.objects.select_for_update().filter(pk__in=wanted).order_by("pk"))
    try:
        measured = _publication_facts(user, album, approve_ids=approving)
    except AlbumError as problem:
        raise _stale(str(problem)) from None
    if _hash(measured["facts"]) != record.impact:
        raise _stale("What publishing this album would do has changed since the summary was "
                     "prepared: a photograph, the cover, another album or the home page moved.")

    audit = albums.audit_data(oauth_client, album_publication_request_uuid=str(record.uuid),
                              approval_mechanism=APPROVAL_MECHANISM,
                              independently_verified_approval=False)
    from wagtail.log_actions import log
    approved = []
    for photo in FieldPhoto.objects.filter(pk__in=approving).order_by("pk"):
        photo.approved_for_publication = True
        photo.save(update_fields=["approved_for_publication", "updated"])
        log(instance=photo, action="opal.photo.approve_with_album", user=user,
            data={**audit, "album_id": album.pk, "show_in_feed": photo.show_in_feed})
        _publication_record(photo, user, audit)
        approved.append(photo.pk)

    revision = album.latest_revision
    try:
        revision.publish(user=user, log_action=True)
    except ValidationError as problem:
        raise _stale("Wagtail refused to publish the album: " + "; ".join(problem.messages))
    from core.models import GalleryAlbumPage
    album = GalleryAlbumPage.objects.get(pk=album.pk)
    log(instance=album, action="opal.album.publish", user=user, revision=revision,
        data={**audit, "revision_id": revision.pk, "approved_photo_ids": approved,
              "impact": record.impact})
    urls = albums.album_urls(album) if visibility.is_album_public(album) else {
        "public_url_en": "", "public_url_ar": ""}
    return {
        "album_publication_request_id": str(record.uuid),
        "album_id": album.pk,
        "published": True,
        "public": visibility.is_album_public(album),
        **urls,
        "revision_id": revision.pk,
        "live_revision_id": album.live_revision_id,
        "approved_photo_ids": approved,
        "shown_count": len(measured["shown"]),
        "cover_photo_id": measured["cover_after"],
        "version": albums.version_of(album),
        "approval_mechanism": APPROVAL_MECHANISM,
        "independently_verified_human_approval": False,
        "approval_note": (
            "This server verified an OAuth identity, the albums:publish scope, Wagtail's publish "
            "permission, the photograph approval permission where photographs were approved, and "
            "a prepared request. It did not and cannot verify that a person approved this: the "
            "confirmation happened in the client's conversation, and the audit trail says so."),
        "audit_recorded": True,
        "restore_note": ("Earlier versions are in the album's revision history in the Wagtail "
                         "admin, where a publisher can review and republish one."),
    }


def _publication_record(photo, user, audit):
    """A PublicationRecord for a photograph that came from an upload batch, so the published
    gallery can say when it went public. Photographs added in the admin have no batch to name,
    and their approval is recorded in the Wagtail log entry above instead."""
    item = (PhotoBatchItem.objects.filter(published_photo=photo, status=PhotoBatchItem.PLACED)
            .select_related("batch", "category").first())
    if item is None or PublicationRecord.objects.filter(item_uuid=item.uuid).exists():
        return
    PublicationRecord.record(item, photo, user, audit={
        "channel": PublicationRecord.MCP,
        "approval_mechanism": APPROVAL_MECHANISM,
        "independently_verified_approval": False,
        "oauth_client_id": audit.get("oauth_client_id", ""),
        "oauth_client_name": audit.get("oauth_client_name", ""),
        "metadata_fingerprint": photo.fingerprint()})


def execute_unpublication(user, request_id, *, confirmation_reference_given="",
                          oauth_client=None):
    """Take the album off the site exactly as the prepared request described, or not at all."""
    _require_unpublication_gates()
    record = _find(user, request_id, AlbumPublicationRequest.UNPUBLISH,
                   confirmation_reference_given, oauth_client)
    return _run(record, lambda claimed: _apply_unpublication(user, claimed, oauth_client))


@transaction.atomic
def _apply_unpublication(user, record, oauth_client) -> dict:
    from core.models import FieldPhoto, GalleryAlbumPage
    try:
        album = albums.get_album(user, record.album_pk, for_update=True)
    except AlbumNotFound:
        raise _stale("The album no longer exists or this account can no longer see it.") from None
    if not album.live:
        # Wagtail's can_unpublish is False for a page that is not live, so the right that
        # matters -- publish -- is asked directly before reporting anything.
        if not album.permissions_for_user(user).can_publish():
            raise AlbumPermissionRefused("This account cannot unpublish albums.")
        # Somebody already took it down. What was asked for is true: report it, as a repeat
        # of a photograph unpublication reports already_unpublished.
        return {"album_unpublication_request_id": str(record.uuid), "album_id": album.pk,
                "unpublished": False, "already_unpublished": True,
                "note": "The album was already unpublished. Nothing was changed."}
    try:
        _require_not_blocked(user, album, unpublishing=True)
    except AlbumError as problem:
        raise _stale(str(problem).replace(" Nothing was changed.", "")) from None
    _require_unpublisher(user, album)
    if album.live_revision_id != record.live_revision_id:
        raise _stale("A different version of the album was published after the summary was "
                     "prepared.")
    live = albums.live_members(album)
    list(FieldPhoto.objects.select_for_update().filter(
        pk__in=sorted({m.photo_id for m in live})).order_by("pk"))
    measured = _unpublication_facts(user, album)
    if _hash(measured["facts"]) != record.impact:
        raise _stale("What unpublishing this album would do has changed since the summary was "
                     "prepared: a photograph, another album or the home page moved.")
    album.unpublish(user=user, log_action=True)
    album = GalleryAlbumPage.objects.get(pk=album.pk)
    from wagtail.log_actions import log
    audit = albums.audit_data(oauth_client, album_unpublication_request_uuid=str(record.uuid),
                              approval_mechanism=APPROVAL_MECHANISM,
                              independently_verified_approval=False)
    log(instance=album, action="opal.album.unpublish", user=user,
        data={**audit, "live_revision_id": record.live_revision_id,
              "photos_leaving_the_site": measured["leaving"], "impact": record.impact})
    return {
        "album_unpublication_request_id": str(record.uuid),
        "album_id": album.pk,
        "unpublished": True,
        "live": album.live,
        "photos_no_longer_visible": measured["leaving"],
        "photos_still_visible_elsewhere": measured["staying"],
        "version": albums.version_of(album),
        "approval_mechanism": APPROVAL_MECHANISM,
        "independently_verified_human_approval": False,
        "approval_note": (
            "This server verified an OAuth identity, the albums:unpublish scope, Wagtail's "
            "publish permission and a prepared request. It did not and cannot verify that a "
            "person approved this."),
        "audit_recorded": True,
        "deletion_note": (
            "Nothing was deleted and no photograph was unapproved. The album keeps its "
            "photographs, their order, its cover and its revisions, and a publisher can publish "
            "it again."),
        "cache_note": (
            "The album page is revalidated on every request, so it stops being served at once "
            "and drops out of the gallery listing and the home page. Image files are not removed "
            "or access-controlled: anyone already holding a direct media URL can keep fetching "
            "it, and a browser or CDN may serve a cached copy of an image for up to an hour."),
    }
