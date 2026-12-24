"""Wagtail's image form, refusing to replace the file of an approved photograph.

The rule itself, and the reasoning behind it, live in :mod:`core.replacement`. This module is
only the place it is enforced on the one web form that can reach an image's file.

What was open
-------------

Publishing a field photograph is guarded: ``approved_for_publication`` is the only route onto
the site, the panel that sets it carries ``permission="core.approve_fieldphoto"``, and over MCP
it takes a prepared request bound to a fingerprint and a confirmation a person gave. None of
that guarded the **bytes**. The photograph points at a Wagtail image, the image edit form
includes the ``file`` field, and replacing the file replaced what the public sees -- with no
approval, no record and no second look. ``BaseImageForm.save`` then deletes the previous file
from storage and drops every rendition, so there was nothing to roll back to.

Who could reach it is the uncomfortable part. Wagtail's image permissions are
``CollectionOwnershipPermissionPolicy(..., owner_field_name="uploaded_by_user")``, and that
policy grants *change* on an instance to a user who holds only *add*, if they uploaded it. A
Gallery Editor holds ``add`` on the Field gallery collection, by design -- that is how they
upload. PR #54 deliberately took ``core.change_fieldphoto`` out of the editor role so that "can
an editor change published content?" had a one-word answer. Through the image form, the answer
was yes.

What is protected, and for whom
--------------------------------

The file of an image behind an **approved, unarchived** field photograph cannot be replaced, by
anybody: no permission exempts an account, superusers included. Changing what a published
photograph shows goes through :mod:`core.replacement` instead -- a new image, attached as a
pending replacement, applied by someone who may approve photographs -- and the approved file
stays on the site until they apply it.

The rule follows approval rather than the gallery feed, so a photograph cleared for publication
but deliberately kept out of the feed is protected too. That is the state an album asset will be
in, and its bytes are every bit as public.

Nothing else about the form changes. An image behind no field photograph, behind one that is not
approved, or behind one that has been archived, is edited exactly as before -- and title,
description, collection, tags and focal point are untouched in every case.

Only one web path reaches the file. ``wagtailimages:edit`` is the single view whose form includes
``file``: ``get_image_multi_form`` (the multi-upload editor) excludes it, the three image bulk
actions are add-tags, add-to-collection and delete, ``wagtail.api`` is not installed, and deletion
is already refused by ``FieldPhoto.image``'s ``on_delete=PROTECT``. Hooking the form base covers
that path for every view that builds a form from it, which is why the guard lives in a form and
not in a view.
"""
from __future__ import annotations

from django.core.exceptions import ValidationError
from wagtail.images.forms import BaseImageForm

from .replacement import file_replacement_refusal


def replacement_refusal(image, user=None):
    """Why this image's file may not be replaced, or None.

    A thin alias over :func:`core.replacement.file_replacement_refusal`, kept because the rule
    reads naturally asked of this module. ``user`` is accepted and ignored on purpose: callers
    used to pass one, and the answer no longer depends on who is asking.
    """
    return file_replacement_refusal(image)


class ProtectedImageForm(BaseImageForm):
    """Wagtail's image form, refusing a file replacement that an approval has not been given for.

    Installed through ``WAGTAILIMAGES_IMAGE_FORM_BASE``, which is Wagtail's own extension point
    for exactly this, so no view is overridden and no URL is re-registered.
    """

    def clean_file(self):
        file = self.cleaned_data.get("file")
        # 'file' is in changed_data only when a new file was actually chosen. Saving the edit
        # form with every other field touched and the file left alone is not a replacement and
        # must not be refused.
        if "file" not in self.changed_data:
            return file
        refusal = file_replacement_refusal(self.instance)
        if refusal:
            raise ValidationError(refusal)
        return file
