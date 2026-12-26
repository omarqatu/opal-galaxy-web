"""Optimistic concurrency between Content MCP and Wagtail admin edit forms.

Content MCP's row locks serialise it with itself, but they cannot protect an admin edit form that
was opened *before* a publication and is submitted *after* it has committed: that form carries
the old values of every field, and saving it would silently put them back. ``select_for_update``
cannot help there, because the form's transaction starts after the publication's has ended.

So every admin edit form of an object Content MCP can publish carries a hidden marker: the last
Content MCP operation executed on that object when the form was rendered. If the form comes back
with an older marker, a Content MCP publication (or restoration) has changed the object since
the form was opened, and the save is refused with a clear message, before anything is written.

* Focused: nothing changes for ordinary admin editing. Two admins editing each other's changes
  are still handled by Wagtail's own concurrent-editing notices, exactly as before.
* Installed through ``base_form_class``, Wagtail's own extension point (the gallery's photograph
  guard uses the same one), so no admin view is overridden.
* A submission without the marker (an older open tab from before this was deployed, a script) is
  not refused: the guard can only compare what it was given.
"""
from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

FIELD = "content_mcp_marker"


def _boundary(instance):
    from .resources import boundary_key
    from .permissions import ContentError
    try:
        return boundary_key(instance)
    except ContentError:
        return None


def latest(instance):
    """(operation pk, reference) of the last executed Content MCP operation on this object."""
    from .models import ContentOperation, ContentOperationItem
    key = _boundary(instance)
    if key is None or instance.pk is None:
        return 0, None
    last = ContentOperationItem.objects.filter(
        boundary=key, operation__state=ContentOperation.EXECUTED).aggregate(
        last=Max("operation_id"))["last"]
    if not last:
        return 0, None
    return last, ContentOperation.objects.filter(pk=last).values_list("reference",
                                                                       flat=True).first()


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
        if submitted in (None, ""):
            return cleaned
        current, reference = latest(self.instance)
        if str(current) != str(submitted).strip():
            raise ValidationError(REFUSAL.format(reference=reference or "a later operation"),
                                  code="content_mcp_conflict")
        return cleaned

    def save(self, *args, **kwargs):
        if getattr(self.instance, "pk", None) is not None:
            _recheck_under_lock(self)
        return super().save(*args, **kwargs)


class StaleAdminForm(RuntimeError):
    """A Content MCP execution committed between this form's validation and its save."""


def _recheck_under_lock(form):
    """Re-check the marker while holding the same row lock Content MCP's execution takes.

    The check in ``clean`` runs before the save, so an execution that commits in between (a
    window of milliseconds) would still be overwritten. Wagtail saves snippets and settings
    inside a transaction, so taking the lock here closes that window: the save waits for the
    execution to commit, sees the new marker and stops, and the transaction rolls back with
    nothing written. Page edits are saved without an enclosing transaction; there the check is
    repeated in a transaction of its own, which narrows the window but cannot hold the lock
    through Wagtail's save (documented limitation)."""
    from . import engine
    submitted = form.data.get(form.add_prefix(FIELD)) if form.is_bound else None
    key = _boundary(form.instance)
    if submitted in (None, "") or key is None:
        return

    def check():
        engine.load_boundary(key, lock=True)
        current, reference = latest(form.instance)
        if str(current) != str(submitted).strip():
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
