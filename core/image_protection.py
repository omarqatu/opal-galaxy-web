"""Stop a published photograph's file being swapped for a different one without approval.

The hole this closes, exactly as it exists today
------------------------------------------------

Publishing a field photograph is guarded: ``approved_for_publication`` is the only route onto the
site, the panel that sets it carries ``permission="core.approve_fieldphoto"``, and over MCP it
takes a prepared request bound to a fingerprint and a confirmation a person gave. None of that
guards the **bytes**. The photograph points at a Wagtail image, and Wagtail's image edit form
includes the ``file`` field -- so replacing the file replaces what the public sees, with no
approval, no record, and no second look.

Who can reach it is the uncomfortable part. Wagtail's image permissions are
``CollectionOwnershipPermissionPolicy(..., owner_field_name="uploaded_by_user")``, and that
policy grants *change* on instances a user owns to a user who holds only *add*. A Gallery Editor
holds ``add`` on the Field gallery collection, by design -- that is how they upload. So an editor
can upload a photograph, have a publisher approve and publish it, and then replace the file
underneath it. PR #54 deliberately took ``core.change_fieldphoto`` out of the editor role so that
"can an editor change published content?" had a one-word answer. Through the image form, the
answer was yes.

The replacement is also destructive: ``BaseImageForm.save`` deletes the previous file from
storage and drops every rendition as soon as the new file is saved. There is nothing to roll back
to afterwards.

What is protected, and what is deliberately not
-----------------------------------------------

Replacing the file of an image behind a **publicly visible** photograph is refused unless the
user holds ``core.approve_fieldphoto`` -- the same permission that governs putting the photograph
on the site in the first place. That is the whole of it, and it is purely restrictive: nobody
gains an ability, and an image behind nothing public, or behind a photograph that is not
approved, is edited exactly as before.

A user who *does* hold ``core.approve_fieldphoto`` may still replace the file, and that still
leaves no publication record. Closing that too means deciding what should happen instead --
refuse outright, or accept the file and withdraw the photograph until it is approved again -- and
both change what the public sees as a side effect of an admin action. That is a decision about
editorial workflow, not a bug fix, so it is written up and left for Omar rather than chosen here.

Only one web path reaches the file. ``wagtailimages:edit`` is the single view whose form includes
``file``: ``get_image_multi_form`` (the multi-upload editor) excludes it, the three image bulk
actions are add-tags, add-to-collection and delete, ``wagtail.api`` is not installed, and deletion
is already refused by ``FieldPhoto.image``'s ``on_delete=PROTECT``. Hooking the form base covers
that path for every view that builds a form from it, which is why the guard lives in a form and
not in a view.
"""
from __future__ import annotations

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from wagtail.images.forms import BaseImageForm

#: The permission that governs putting a photograph on the site, and so also governs changing
#: the bytes of one that is already there. Named once.
APPROVE_PERMISSION = "core.approve_fieldphoto"


def replacement_refusal(image, user):
    """Why this user may not replace this image's file, or None if they may.

    Kept apart from the form so that the rule can be asked about -- in a test, in a template, or
    by a future view -- without building a form to ask it.
    """
    if image is None or not image.pk:
        return None                      # a new upload replaces nothing
    from . import visibility
    visible = list(visibility.visible_photos_for_image(image))
    if not visible:
        return None                      # nothing public depends on these bytes
    if user is not None and user.has_perm(APPROVE_PERMISSION):
        return None
    titles = ", ".join(str(photo) for photo in visible[:3])
    if len(visible) > 3:
        titles += f" (+{len(visible) - 3})"
    return _(
        "This image is on the public gallery (%(titles)s), so its file cannot be replaced here. "
        "Replacing it would change what visitors see without anyone approving the new "
        "photograph. Ask someone who can approve photographs for publication to withdraw it "
        "first, or upload the new photograph as a new image."
    ) % {"titles": titles}


class ProtectedImageForm(BaseImageForm):
    """Wagtail's image form, refusing a file replacement that would change the live gallery.

    Installed through ``WAGTAILIMAGES_IMAGE_FORM_BASE``, which is Wagtail's own extension point
    for exactly this, so no view is overridden and no URL is re-registered. Every other field --
    title, description, collection, tags, focal point -- behaves as it always did.
    """

    def __init__(self, *args, **kwargs):
        # BaseCollectionMemberForm pops 'user' and does not keep it, and the rule needs it.
        self.user = kwargs.get("user")
        super().__init__(*args, **kwargs)

    def clean_file(self):
        file = self.cleaned_data.get("file")
        # 'file' is in changed_data only when a new file was actually chosen. Saving the edit
        # form with every other field touched and the file left alone is not a replacement and
        # must not be refused.
        if "file" not in self.changed_data:
            return file
        refusal = replacement_refusal(self.instance, self.user)
        if refusal:
            raise ValidationError(refusal)
        return file
