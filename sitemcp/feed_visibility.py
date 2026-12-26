"""Showing or hiding a photograph's own card in the gallery feed, over MCP, in two steps.

``FieldPhoto.show_in_feed`` decides whether an approved photograph has its own card in the
public gallery, separately from any album it is in. Until now only the Wagtail admin could
change it. These two operations change that one field and nothing else:

* never ``approved_for_publication`` -- showing a card needs the photograph already approved
  and not archived, and hiding one unapproves nothing;
* never album membership, a cover, the home page settings, the text or the file.

The person is shown the complete effect first, measured rather than predicted: the change is
applied inside a transaction that is rolled back, and the site is read before and after --
which photographs gain or lose their card, which stop being visible anywhere at all, the home
page cards, and every public album (which must not move). Execution re-measures under row locks
and refuses if any photograph or that effect has changed since the person said yes.

Gates, all checked at preparation and again at execution:

* ``OPAL_MCP_ALBUMS_ENABLED`` (these tools ship with album management) and, per direction,
  ``OPAL_MCP_PUBLICATION_ENABLED`` to show or ``OPAL_MCP_UNPUBLICATION_ENABLED`` to hide;
* the ``gallery:feed`` scope, which is consent-only and never added to an existing token;
* ``core.approve_fieldphoto`` -- the same permission the admin requires for this field.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from . import album_publication as ap
from . import albums
from .albums import AlbumDisabled, AlbumError, AlbumNotFound, AlbumPermissionRefused
from .models import FeedVisibilityRequest

#: The most photographs one request may change: a person cannot meaningfully confirm more.
MAX_PHOTOS = 100

APPROVAL_MECHANISM = ap.APPROVAL_MECHANISM


# ---------------------------------------------------------------- gates
def _require_gates(operation):
    albums.require_enabled()
    if operation == FeedVisibilityRequest.SHOW and not ap._publication_flag():
        raise AlbumDisabled(
            "Showing photographs in the gallery feed through MCP is switched off on this site "
            "(OPAL_MCP_PUBLICATION_ENABLED). A publisher can tick 'Show in gallery feed' in the "
            "Wagtail admin.")
    if operation == FeedVisibilityRequest.HIDE and not ap._unpublication_flag():
        raise AlbumDisabled(
            "Hiding photographs from the gallery feed through MCP is switched off on this site "
            "(OPAL_MCP_UNPUBLICATION_ENABLED). A publisher can untick 'Show in gallery feed' in "
            "the Wagtail admin.")


def _require_permission(user):
    from .views import can_approve
    if not (albums._active(user) and can_approve(user)):
        raise AlbumPermissionRefused(
            "Showing or hiding a photograph in the gallery feed needs the 'approve field "
            "photos' permission (core.approve_fieldphoto), as it does in the Wagtail admin.")


def feed_tools_enabled() -> bool:
    from .publication import publication_enabled
    from .unpublication import unpublication_enabled
    return albums.albums_mcp_enabled() and (publication_enabled() or unpublication_enabled())


def _operation(show_in_feed) -> str:
    if not isinstance(show_in_feed, bool):
        raise AlbumError("show_in_feed must be true (give each photograph its own card in the "
                         "gallery feed) or false (take its own card out of the feed).")
    return FeedVisibilityRequest.SHOW if show_in_feed else FeedVisibilityRequest.HIDE


def _photo_ids(photo_ids) -> list[int]:
    if not isinstance(photo_ids, (list, tuple)) or not photo_ids:
        raise AlbumError("photo_ids must be a non-empty list of photo_id values.")
    if len(photo_ids) > MAX_PHOTOS:
        raise AlbumError(f"At most {MAX_PHOTOS} photographs per request.")
    ids = []
    for value in photo_ids:
        pk = albums._positive_int("photo_id", value)
        if pk not in ids:
            ids.append(pk)
    return ids


# ---------------------------------------------------------------- measuring
def _facts(operation, ids) -> dict:
    """Everything the person is told, measured. Raises if the request cannot be honoured."""
    from core import visibility
    from core.models import FieldPhoto

    photos = FieldPhoto.objects.select_related("category").in_bulk(ids)
    missing = [pk for pk in ids if pk not in photos]
    if missing:
        raise AlbumNotFound(f"No photograph with photo_id {', '.join(map(str, missing))}. Use "
                            "opal_gallery_search_media to find the photo_id.")
    target = operation == FeedVisibilityRequest.SHOW
    if target:
        problems = []
        for pk in ids:
            photo = photos[pk]
            if visibility.is_archived(photo):
                problems.append(f"photo_id {pk} is archived")
            elif not photo.approved_for_publication:
                problems.append(f"photo_id {pk} is not approved for publication")
        if problems:
            raise AlbumError(
                "Nothing was prepared: " + "; ".join(problems) + ". Only an approved, "
                "unarchived photograph can have its own card in the gallery feed. Approving one "
                "is done by publishing it (the review page, or an album publication), never by "
                "this tool.")
    changing = [pk for pk in ids if bool(photos[pk].show_in_feed) != target]
    unchanged = [pk for pk in ids if pk not in changing]
    if not changing:
        raise AlbumError(
            "Nothing to change: every photograph named is already "
            + ("shown in" if target else "hidden from") + " the gallery feed.")

    def apply():
        FieldPhoto.objects.filter(pk__in=changing).update(show_in_feed=target)

    before, after = ap._simulate(apply, ids)
    entries = []
    for pk in ids:
        photo = photos[pk]
        was, now = before["exposure"].get(pk, {}), after["exposure"].get(pk, {})
        entries.append({
            "photo_id": pk, "title_en": photo.title_en or "", "title_ar": photo.title_ar or "",
            "changes": pk in changing,
            "show_in_feed_before": bool(photo.show_in_feed),
            "show_in_feed_after": target if pk in changing else bool(photo.show_in_feed),
            "in_feed_before": bool(was.get("in_feed")), "in_feed_after": bool(now.get("in_feed")),
            "public_album_ids": now.get("public_album_ids", []),
            "visible_anywhere_after": bool(now.get("in_feed") or now.get("public_album_ids")),
            "approved_for_publication": bool(photo.approved_for_publication),
        })
    cards_before, cards_after = before["cards"], after["cards"]
    home_added = [c for c in cards_after if c not in cards_before]
    home_removed = [c for c in cards_before if c not in cards_after]
    albums_moved = sorted(pk for pk in set(before["albums"]) | set(after["albums"])
                          if before["albums"].get(pk) != after["albums"].get(pk))
    material = {"operation": operation, "ids": ids, "changing": changing,
                "before": before, "after": after}
    return {
        "photos": photos, "changing": changing, "unchanged": unchanged, "entries": entries,
        "home_added": home_added, "home_removed": home_removed,
        "home_order_changed": cards_before != cards_after,
        "albums_moved": albums_moved, "impact": ap._hash(material),
    }


def _summary(record, facts) -> dict:
    show = record.operation == FeedVisibilityRequest.SHOW
    entries = facts["entries"]
    invisible = [e["photo_id"] for e in entries
                 if e["changes"] and not e["visible_anywhere_after"]]
    summary = {
        "feed_visibility_request_id": str(record.uuid),
        "confirmation_reference": confirmation_reference(record),
        "operation": record.operation,
        "show_in_feed": show,
        "expires_at": record.expires.isoformat(),
        "changing_count": len(facts["changing"]),
        "unchanged_count": len(facts["unchanged"]),
        "photos": entries,
        "become_invisible_everywhere": invisible,
        "homepage": {
            "cards_added": [{"kind": k, "id": i} for k, i in facts["home_added"]],
            "cards_removed": [{"kind": k, "id": i} for k, i in facts["home_removed"]],
            "order_changed": facts["home_order_changed"],
        },
        "albums_changed": facts["albums_moved"],
        "unchanged_by_this": [
            "approval (approved_for_publication)", "album membership and covers",
            "public albums", "featured and home page settings", "text, category and file"],
        "nothing_changed_yet": True,
    }
    summary["human_summary"] = _text(summary)
    return summary


def _text(summary) -> str:
    verb = "shown in" if summary["show_in_feed"] else "hidden from"
    lines = [f"{summary['changing_count']} photograph(s) would be {verb} the gallery feed "
             "(their own card), and nothing else about them would change."]
    for entry in summary["photos"]:
        title = entry["title_en"] or entry["title_ar"] or f"photo_id {entry['photo_id']}"
        if not entry["changes"]:
            lines.append(f"- {title}: already {verb} the feed; unchanged.")
            continue
        where = (f"still in {len(entry['public_album_ids'])} public album(s)"
                 if entry["public_album_ids"] else "in no public album")
        lines.append(f"- {title}: {verb} the feed; {where}.")
    if summary["become_invisible_everywhere"]:
        lines.append(f"{len(summary['become_invisible_everywhere'])} photograph(s) would no "
                     "longer be visible anywhere on the website. Nothing is deleted or "
                     "unapproved; direct media URLs are not revoked.")
    home = summary["homepage"]
    if home["cards_added"] or home["cards_removed"]:
        lines.append(f"Home page: {len(home['cards_added'])} card(s) added, "
                     f"{len(home['cards_removed'])} removed.")
    elif home["order_changed"]:
        lines.append("Home page: the cards change order.")
    else:
        lines.append("Home page: no change.")
    lines.append("Approval, albums, covers and every other setting stay as they are. Nothing "
                 "has changed yet.")
    return "\n".join(lines)


def confirmation_reference(record) -> str:
    import hashlib
    return hashlib.sha256(
        f"feed-{record.operation}:{record.uuid}:{record.created.isoformat()}".encode()
    ).hexdigest()[:12]


# ---------------------------------------------------------------- the two steps
def prepare(user, *, photo_ids, show_in_feed, oauth_client=None) -> tuple:
    operation = _operation(show_in_feed)
    _require_gates(operation)
    _require_permission(user)
    ids = _photo_ids(photo_ids)
    facts = _facts(operation, ids)
    record = FeedVisibilityRequest.objects.create(
        operation=operation, user=user,
        oauth_client=oauth_client if getattr(oauth_client, "pk", None) else None,
        photo_ids=ids, changing=facts["changing"],
        fingerprints={str(pk): facts["photos"][pk].fingerprint() for pk in ids},
        impact=facts["impact"], expires=timezone.now() + ap._lifetime())
    summary = _summary(record, facts)
    record.summary = summary
    record.save(update_fields=["summary"])
    return record, summary


def _find(user, request_id, confirmation_reference_given, oauth_client):
    from django.core.exceptions import ValidationError
    try:
        record = FeedVisibilityRequest.objects.get(uuid=str(request_id).strip())
    except (FeedVisibilityRequest.DoesNotExist, ValidationError, ValueError, TypeError):
        record = None
    if record is None or record.user_id != user.pk:
        raise AlbumError(f"No feed visibility request {request_id}. Prepare one with "
                         "opal_gallery_prepare_feed_visibility.")
    if record.oauth_client_id != getattr(oauth_client, "pk", None):
        raise AlbumError("This feed visibility request was prepared by a different connection. "
                         "Prepare a new one from this connection.")
    if confirmation_reference(record) != (confirmation_reference_given or "").strip():
        raise AlbumError("The confirmation reference does not match this feed visibility "
                         "request. Use the confirmation_reference that "
                         "opal_gallery_prepare_feed_visibility returned.")
    return record


def execute(user, request_id, *, confirmation_reference_given="", oauth_client=None) -> dict:
    """Change exactly what a prepared request described, or nothing. Single use; a retry of a
    request already executed replays its result."""
    record = _find(user, request_id, confirmation_reference_given, oauth_client)
    _require_gates(record.operation)
    try:
        with transaction.atomic():
            locked = FeedVisibilityRequest.objects.select_for_update(of=("self",)).get(
                pk=record.pk)
            if locked.state == FeedVisibilityRequest.CONSUMED and locked.result:
                return {**locked.result, "idempotent_replay": True}
            usable, reason = locked.usable()
            if not usable:
                raise AlbumError(str(reason))
            result = _apply(user, locked, oauth_client)
            locked.state = FeedVisibilityRequest.CONSUMED
            locked.consumed_at = timezone.now()
            locked.result = result
            locked.save(update_fields=["state", "consumed_at", "result"])
            return result
    except AlbumError:
        FeedVisibilityRequest.objects.filter(
            pk=record.pk, state=FeedVisibilityRequest.PENDING).update(
            state=FeedVisibilityRequest.CANCELLED)
        raise


def _apply(user, record, oauth_client) -> dict:
    from wagtail.log_actions import log

    from core.models import FieldPhoto
    _require_permission(user)
    locked = list(FieldPhoto.objects.select_for_update().filter(pk__in=record.photo_ids)
                  .order_by("pk"))
    if len(locked) != len(record.photo_ids):
        raise ap._stale("A photograph in this request no longer exists.")
    for photo in locked:
        if photo.fingerprint() != record.fingerprints.get(str(photo.pk)):
            raise ap._stale(f"photo_id {photo.pk} has changed since the summary was shown.")
    try:
        facts = _facts(record.operation, list(record.photo_ids))
    except AlbumError as problem:
        raise ap._stale(str(problem)) from None
    if facts["impact"] != record.impact or facts["changing"] != list(record.changing):
        raise ap._stale("What this change would do on the website is no longer what the person "
                        "was told (the home page, an album or a photograph moved).")
    target = record.operation == FeedVisibilityRequest.SHOW
    action = "opal.photo.feed_show" if target else "opal.photo.feed_hide"
    audit = albums.audit_data(oauth_client, feed_visibility_request_id=str(record.uuid),
                              approval_mechanism=APPROVAL_MECHANISM)
    changed = []
    for photo in locked:
        if photo.pk not in record.changing:
            continue
        before = bool(photo.show_in_feed)
        # One field (and the modification time). Approval, albums, covers, home page settings,
        # text, category and file are not touched; update_fields says so.
        photo.show_in_feed = target
        photo.save(update_fields=["show_in_feed", "updated"])
        log(instance=photo, action=action, user=user,
            data={**audit, "show_in_feed_before": before, "show_in_feed_after": target})
        changed.append(photo.pk)
    return {
        "feed_visibility_request_id": str(record.uuid),
        "operation": record.operation,
        "changed_photo_ids": changed,
        "unchanged_photo_ids": [pk for pk in record.photo_ids if pk not in changed],
        "show_in_feed": target,
        "approval_mechanism": APPROVAL_MECHANISM,
        "independently_verified_human_approval": False,
        "note": ("This server verified an OAuth identity, the gallery:feed scope, the 'approve "
                 "field photos' permission and a confirmation reference. It cannot verify that "
                 "a person, rather than the assistant, answered yes."),
    }
