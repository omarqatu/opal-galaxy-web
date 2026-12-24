"""Published image files do not change. A replacement is a new file that someone approves.

The rule, in one sentence
-------------------------

Once a field photograph is **approved and not archived**, the bytes behind it are immutable for
everyone -- editors, publishers, superusers alike -- and the only way to change what that
photograph shows is to upload a new image, attach it as a *pending* replacement, and have
somebody who may approve photographs apply it. Until they do, the published file is exactly the
file that was approved.

Why protection follows approval and not the feed
------------------------------------------------

An earlier version guarded only photographs a visitor could find as an entry of their own. That
is too narrow the moment albums exist: a photograph cleared for publication but deliberately kept
out of the feed will be shown inside an album, and its bytes are every bit as public. So the test
is ``approved_for_publication AND NOT archived`` -- :data:`core.visibility.AVAILABLE_FOR_PLACEMENT`,
the same predicate an album will use to decide whether it may show something.

Archiving is the deliberate way out. An archived photograph is on no page and in no album, so
nothing public depends on its bytes and they become editable again.

Why no permission exempts anyone
---------------------------------

Holding ``core.approve_fieldphoto`` means being trusted to decide what goes on the site. It does
not mean being able to change what is already on the site without that decision being made and
recorded. A publisher who swaps a file in the image form has approved nothing: there is no
record, no second look, and -- because ``BaseImageForm.save`` deletes the old file and every
rendition the moment the new one is saved -- nothing to go back to. The replacement flow gives
them the same outcome with the decision made explicitly and written down, so the permission check
belongs on *applying a replacement*, not on *avoiding one*.

What is guarded, and where
---------------------------

* the **file** of a protected image -- :func:`file_replacement_refusal`, enforced in
  ``core.image_protection.ProtectedImageForm``;
* **repointing** a protected photograph at a different image -- :func:`image_change_refusal`,
  enforced in ``FieldPhoto.clean``;
* **applying** a pending replacement -- :func:`apply_pending_replacement`, which takes the row
  lock, checks the permission, and is the only thing in the project that moves
  ``pending_image`` onto ``image``.
"""
from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import visibility

#: The permission that decides what is on the site, and so also what replaces it.
APPROVE_PERMISSION = "core.approve_fieldphoto"

#: The name the Wagtail admin log records a replacement under.
LOG_ACTION = "core.apply_image_replacement"


# ---------------------------------------------------------------- what is protected
def protected_photos_for_image(image):
    """Field photographs using this image whose bytes the public depends on.

    Approved and not archived -- which covers a photograph with a card of its own and one that
    is only ever shown inside something else. The feed flag is deliberately not consulted.
    """
    return visibility.placeable_photos(visibility.photos_for_image(image))


def image_is_protected(image) -> bool:
    if image is None or not getattr(image, "pk", None):
        return False                      # a new upload replaces nothing
    return protected_photos_for_image(image).exists()


def _named(photos, limit: int = 3) -> str:
    names = ", ".join(str(photo) for photo in photos[:limit])
    if len(photos) > limit:
        names += f" (+{len(photos) - limit})"
    return names


def file_replacement_refusal(image):
    """Why this image's file may not be replaced, or None.

    Takes no user: nobody is exempt. The signature says so more plainly than a comment could.
    """
    if not image_is_protected(image):
        return None
    photos = list(protected_photos_for_image(image))
    return _(
        "This image file is approved for publication (%(titles)s) and cannot be replaced. "
        "A published file never changes in place: upload the new photograph as a new image, "
        "choose it under 'Replacement image awaiting approval' on the field photo, and ask "
        "someone who can approve photographs to apply it. The current image stays on the site "
        "until they do."
    ) % {"titles": _named(photos)}


def image_change_refusal(photo):
    """Why this photograph may not be repointed at a different image, or None.

    The sibling of the rule above. Blocking the file but allowing the foreign key to be swung
    at some other image would leave the same hole with one more step in it.
    """
    if photo is None or not photo.pk:
        return None
    if not visibility.is_available_for_placement(photo):
        return None
    return _(
        "This photo is approved for publication, so the image it shows cannot be changed here. "
        "Choose the new file under 'Replacement image awaiting approval' instead: the photo "
        "keeps showing the approved image until somebody who can approve photographs applies "
        "the replacement."
    )


# ---------------------------------------------------------------- applying a replacement
class ReplacementError(Exception):
    """Nothing was applied, and nothing changed."""


@transaction.atomic
def apply_pending_replacement(photo_pk: int, user):
    """Swap an approved photograph's image for the replacement waiting on it.

    The one place ``pending_image`` ever moves onto ``image``. It takes the row lock first, so
    two people applying at once resolve to one application and one no-op rather than to two log
    entries and a lost update -- and so that an approval or a withdrawal landing at the same
    moment serialises against it instead of interleaving with it.

    Returns the photograph. Raises :class:`ReplacementError` if there is nothing to apply, and
    ``PermissionDenied`` if the account may not approve photographs.
    """
    from .models import FieldPhoto

    if not (user is not None and user.has_perm(APPROVE_PERMISSION)):
        raise PermissionDenied(
            "Applying a replacement image needs the 'Can approve field photos for publication' "
            "permission (core.approve_fieldphoto).")

    # The bare row, with no select_related. Two reasons, and the second one cost a test to
    # find. PostgreSQL refuses FOR UPDATE on the nullable side of an outer join, which
    # select_related("pending_image") would produce -- and even with of=("self",) to avoid
    # that, a locking SELECT across a join can fail to see the row at all once the transaction
    # it waited for has updated it, because the re-check after the lock is released runs
    # against the join rather than the single row. Locking one table avoids both. The two
    # related objects are fetched lazily below; this is one photograph, not a listing.
    photo = FieldPhoto.objects.select_for_update().get(pk=photo_pk)
    if photo.pending_image_id is None:
        raise ReplacementError("There is no replacement image waiting on this photo.")
    if photo.pending_image_id == photo.image_id:
        # Not an error worth raising -- the end state is the one that was asked for -- but the
        # pending row is cleared so the admin stops offering to apply it.
        photo.pending_image = None
        photo.pending_image_set_at = None
        photo.pending_image_set_by = None
        photo.save(update_fields=["pending_image", "pending_image_set_at",
                                  "pending_image_set_by", "updated"])
        raise ReplacementError("The replacement is already the image this photo shows.")

    replaced = photo.image
    photo.image = photo.pending_image
    photo.pending_image = None
    photo.pending_image_set_at = None
    photo.pending_image_set_by = None
    # ``image`` is saved here and nowhere else in this module, and the old Wagtail image is left
    # alone: it keeps its file, its renditions and its id, so the change is reversible by hand
    # and nothing that still points at it breaks.
    photo.save(update_fields=["image", "pending_image", "pending_image_set_at",
                              "pending_image_set_by", "updated"])

    _log(photo, user, replaced)
    return photo


def set_pending_replacement(photo, image, user):
    """Attach a replacement without applying it. Nothing public changes."""
    photo.pending_image = image
    photo.pending_image_set_at = timezone.now() if image is not None else None
    photo.pending_image_set_by = user if image is not None else None
    photo.save(update_fields=["pending_image", "pending_image_set_at",
                              "pending_image_set_by", "updated"])
    return photo


def _log(photo, user, replaced):
    """Write the replacement to the Wagtail admin log. Never takes the operation down with it."""
    try:
        from wagtail.log_actions import log
        log(instance=photo, action=LOG_ACTION, user=user, data={
            "replaced_image_id": getattr(replaced, "pk", None),
            "replaced_image_title": str(getattr(replaced, "title", "")),
            "new_image_id": photo.image_id,
            "new_image_title": str(photo.image.title),
        })
    except Exception:  # noqa: BLE001 -- the swap is committed; a logging failure must not undo it
        pass


def validate(photo):
    """Model-level enforcement, called from ``FieldPhoto.clean``.

    Two things are refused: repointing a protected photograph at a different image, and offering
    a replacement that is the image already shown (which would be a no-op dressed up as a
    pending decision).
    """
    errors = {}
    if photo.pk:
        previous = type(photo).objects.filter(pk=photo.pk).values(
            "image_id", "approved_for_publication", "archived_at").first()
        if previous and photo.image_id != previous["image_id"]:
            # Judged on the photograph as it is *stored*, not as this form would leave it: a form
            # that unticks approval and swings the image in one save must not let the second
            # change ride on the first.
            stored = type(photo)(approved_for_publication=previous["approved_for_publication"],
                                 archived_at=previous["archived_at"], pk=photo.pk)
            refusal = image_change_refusal(stored)
            if refusal:
                errors["image"] = refusal
    if photo.pending_image_id and photo.pending_image_id == photo.image_id:
        errors["pending_image"] = _(
            "This is the image the photo already shows. Choose a different file, or clear the "
            "field.")
    if errors:
        raise ValidationError(errors)
