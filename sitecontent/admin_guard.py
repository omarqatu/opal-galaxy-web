"""Optimistic concurrency between Content MCP and Wagtail admin edit forms.

Content MCP's row locks serialise it with itself, but they cannot protect an admin edit form that
was opened *before* a publication and is submitted *after* it has committed: that form carries
the old values of every field, and saving it would silently put them back. ``select_for_update``
cannot help there, because the form's transaction starts after the publication's has ended.

So every admin edit form of an object Content MCP can publish carries a hidden marker: the last
committed Content MCP change to that object when the form was rendered. If the form comes back
with an older marker, a Content MCP publication (or restoration) has changed the object since
the form was opened, and the save is refused with a clear message, before anything is written.

The marker is the newest ``ContentOperationItem`` id of the object, not the newest operation id.
Operations are numbered when they are *prepared* and may be executed in another order (two
operations on different fields of a brand or of the working hours), so the largest operation id
says nothing about which change came last. Items are written only by an execution, inside its
transaction, while it holds the object's row lock; the next execution on the same object waits
for that lock, so its items are numbered after the earlier ones committed. Failed, cancelled,
expired and rolled-back operations leave no items, so they never move the marker.

* Focused: nothing changes for ordinary admin editing. Two admins editing each other's changes
  are still handled by Wagtail's own concurrent-editing notices, exactly as before.
* Installed through ``base_form_class``, Wagtail's own extension point (the gallery's photograph
  guard uses the same one), so no admin view is overridden.
* A submission without the marker is refused only when Content MCP has changed the object:
  the real edit forms always render it, and before the first Content MCP change there is nothing
  it could overwrite (a tab opened before deployment, or while Content MCP was off, still saves).
* Refusals: a stale form found while validating is shown again with the person's own input and
  the message. One found at save time (an execution committed in between) rolls the save back,
  and ``ContentMcpAdminMiddleware`` turns it into the same message on the reloaded edit page
  instead of a server error. The page edit view runs in one transaction there, so the save-time
  check holds the row lock until Wagtail has finished saving and publishing.
"""
from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction

FIELD = "content_mcp_marker"


def _boundary(instance):
    from .resources import boundary_key
    from .permissions import ContentError
    try:
        return boundary_key(instance)
    except ContentError:
        return None


def latest(instance):
    """(marker, reference): the newest committed Content MCP change to this object, as the id
    of the item an execution wrote, and the reference of that execution. One query."""
    from .models import ContentOperation, ContentOperationItem
    key = _boundary(instance)
    if key is None or instance.pk is None:
        return 0, None
    last = ContentOperationItem.objects.filter(
        boundary=key, operation__state=ContentOperation.EXECUTED).order_by("-pk").values_list(
        "pk", "operation__reference").first()
    return last if last else (0, None)


REFUSAL = ("This item was changed through Content MCP ({reference}) after you opened this form. "
           "Your edits were not saved, so that the published change is not overwritten. Reload "
           "the page to see the current content, then make your edit again.")


class ContentMcpGuard:
    """Form mixin: render the marker, refuse a stale submission."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if getattr(self.instance, "pk", None) is not None:
            self.fields[FIELD] = forms.CharField(required=False, widget=forms.HiddenInput,
                                                 initial=str(latest(self.instance)[0]))

    def clean(self):
        cleaned = super().clean()
        if getattr(self.instance, "pk", None) is None or not self.is_bound:
            return cleaned
        submitted = self.data.get(self.add_prefix(FIELD))
        current, reference = latest(self.instance)
        if _stale(submitted, current):
            raise ValidationError(REFUSAL.format(reference=reference or "a later operation"),
                                  code="content_mcp_conflict")
        return cleaned

    def save(self, *args, **kwargs):
        if getattr(self.instance, "pk", None) is not None:
            _recheck_under_lock(self)
        return super().save(*args, **kwargs)


def _stale(submitted, current) -> bool:
    if submitted in (None, ""):
        # No marker: harmless while Content MCP has never changed this object; afterwards the
        # form cannot show it was opened after the latest change, so it is refused.
        return bool(current)
    return str(current) != str(submitted).strip()


class StaleAdminForm(RuntimeError):
    """A Content MCP execution committed between this form's validation and its save."""


def _recheck_under_lock(form):
    """Re-check the marker while holding the same row lock Content MCP's execution takes.

    The check in ``clean`` runs before the save, so an execution that commits in between (a
    window of milliseconds) would still be overwritten. Wagtail saves snippets and settings
    inside a transaction, so taking the lock here closes that window: the save waits for the
    execution to commit, sees the new marker and stops, and the transaction rolls back with
    nothing written. Page edits are saved without an enclosing transaction; there the check is
    repeated in a transaction of its own. ``ContentMcpAdminMiddleware`` runs the admin page edit
    view in one transaction, so there the lock is held until Wagtail has saved and published;
    only a programmatic page form saved outside a transaction keeps the narrow window."""
    from . import engine
    if not form.is_bound:
        return
    submitted = form.data.get(form.add_prefix(FIELD))
    key = _boundary(form.instance)
    if key is None:
        return

    def check():
        engine.load_boundary(key, lock=True)
        current, reference = latest(form.instance)
        if _stale(submitted, current):
            raise StaleAdminForm(REFUSAL.format(reference=reference or "a later operation"))

    if transaction.get_connection().in_atomic_block:
        check()
    else:
        with transaction.atomic():
            check()


def guarded(form_class):
    if issubclass(form_class, ContentMcpGuard):
        return form_class
    return type(f"ContentMcpGuarded{form_class.__name__}", (ContentMcpGuard, form_class), {})


def install():
    """Give every model whose objects Content MCP publishes a guarded admin form."""
    from catalog.models import Brand, ProductCategory
    from core.models import ContactNumbers, ContentPage, HomePage, ServicePage
    from wagtail.admin.forms import WagtailAdminModelForm, WagtailAdminPageForm

    for model in (HomePage, ServicePage, ContentPage):
        model.base_form_class = guarded(getattr(model, "base_form_class", WagtailAdminPageForm))
    for model in (ProductCategory, Brand, ContactNumbers):
        model.base_form_class = guarded(getattr(model, "base_form_class", WagtailAdminModelForm))
