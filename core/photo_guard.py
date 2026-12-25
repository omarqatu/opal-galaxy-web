"""A published photograph is not editable by someone who cannot publish.

P1 froze the **image file** of an approved photograph: replacing it needs an upload and an
explicit approval, for everyone including superusers. This is the same idea for everything
else about it. Once a photograph is on the site, its words and its placement are published
content, and changing them puts something new in front of a visitor. So the account that may
change them is the account that may approve them.

Why this exists rather than a panel permission. Only ``approved_for_publication`` and
``show_in_feed`` carry ``permission="core.approve_fieldphoto"`` on their panels. Everything
else -- the alt text a visitor's screen reader reads, the caption under the photograph, and
``featured`` / ``show_on_homepage`` / ``home_order`` / ``sort_order``, which decide where on
the site it turns up -- was editable by anyone holding ``change_fieldphoto``. That is the
whole of the gallery editor role, so granting it handed an editor the power to put a live
photograph on the home page, or to rewrite the text under it, without anyone approving.

A photograph that is **not** public is a different matter: preparing one is exactly the
editor's job, and nothing they do to it reaches a visitor until it is approved. The rule is
about live photographs only.
"""
from django.core.exceptions import ValidationError
from wagtail.admin.forms.models import WagtailAdminModelForm

from core import visibility

#: The permission that means "trusted to decide what the public sees".
APPROVE = "core.approve_fieldphoto"

#: What a visitor reads or is shown. Changing any of these on a live photograph changes the
#: site. ``image`` is handled separately and more strictly by ``core.replacement``.
GUARDED_FIELDS = (
    "alt_en", "alt_ar", "title_en", "title_ar", "caption_en", "caption_ar",
    "category",
    "featured", "show_on_homepage", "home_order", "sort_order",
)

#: Said once, so the form, the bulk actions and the tests cannot drift apart.
REFUSAL = ("This photograph is published. Its text and its placement can only be changed by "
           "someone who can approve photographs for publication "
           "(core.approve_fieldphoto). Withdraw its approval first, or ask a publisher.")


def is_protected(photo) -> bool:
    """Whether this photograph is one the public can be shown.

    The same predicate the albums use for eligibility and ``core.replacement`` uses to freeze
    the file: approved and not archived. One rule, so a photograph cannot be protected for one
    purpose and open for another.
    """
    return visibility.is_available_for_placement(photo)


def may_change(photo, user) -> bool:
    """Whether ``user`` may change this photograph's text or placement at all."""
    if photo is None or not is_protected(photo):
        return True
    return bool(user is not None and user.has_perm(APPROVE))


def refusal(photo, user, fields=None):
    """``None`` if the change is allowed, else the sentence to show.

    ``fields`` narrows the question to the fields actually being changed, so saving a
    protected photograph without touching any of them -- which is what pressing Save on an
    unchanged form does -- is not refused.
    """
    if may_change(photo, user):
        return None
    if fields is not None and not (set(fields) & set(GUARDED_FIELDS)):
        return None
    return REFUSAL


# ---------------------------------------------------------------- the admin edit form
class GuardedFieldPhotoForm(WagtailAdminModelForm):
    """FieldPhoto's admin form, refusing a guarded change to a published photograph.

    Installed as ``FieldPhoto.base_form_class``, which is Wagtail's own extension point, so no
    view is overridden. ``for_user`` is set by the edit view, so the form knows who is asking.
    """

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk is None:            # a new photograph is not published yet
            return cleaned
        # The row as it stands in the database, not ``self.instance``, which the form has
        # already written the new values onto. Otherwise withdrawing approval and rewriting
        # the text in one save would be checked against the new, unapproved state and allowed.
        saved = type(self.instance).objects.filter(pk=self.instance.pk).first()
        message = refusal(saved, getattr(self, "for_user", None), self.changed_data)
        if message:
            guarded = set(self.changed_data) & set(GUARDED_FIELDS)
            for field in sorted(guarded):
                self.add_error(field if field in self.fields else None, message)
            if not self.errors:
                raise ValidationError(message)
        return cleaned
