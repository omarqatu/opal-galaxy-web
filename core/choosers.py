"""Choosing a photograph in the admin, with the photograph visible.

A snippet chooser shows an icon and a title. For most snippets that is right: a category is
its name. A photograph is not its name -- "Midea 5 ton" is true of a great many photographs,
and an album of nine of them was nine identical grey icons with nine lines of text. Curating
a gallery means seeing it, so both halves of the chooser carry the picture: the modal that
lists them, and the field that shows the one already chosen.

The modal also carries the visibility state, because approval is what makes a photograph
eligible for an album. Choosing an unapproved one is allowed -- it is how an album is built
ahead of a publication -- but it must be a choice made knowingly rather than a surprise when
the album goes live a photograph short.
"""
from django import forms
from django.utils.functional import cached_property
from django.templatetags.static import static
from django.utils.translation import gettext_lazy as _
from wagtail.admin.ui.tables import Column
from wagtail.admin.widgets import BaseChooser
from wagtail.images.shortcuts import get_rendition_or_not_found
from wagtail.snippets.views.chooser import (ChooseResultsView, ChooseView,
                                            SnippetChosenMultipleView, SnippetChosenView)
from wagtail.snippets.views.chooser import SnippetChooserViewSet
from wagtail.snippets.widgets import AdminSnippetChooser

#: Big enough to tell two roof-top condensers apart, small enough for a long list.
THUMBNAIL = "fill-80x80"


def thumbnail(photo):
    """``{url, width, height}`` for one photograph, or empty when it has no image.

    Never raises: a chooser that cannot draw a thumbnail must still let someone choose.
    """
    image = getattr(photo, "image", None)
    if image is None:
        return {}
    try:
        rendition = get_rendition_or_not_found(image, THUMBNAIL)
    except Exception:                                    # a missing file, a broken rendition
        return {}
    return {"url": rendition.url, "width": rendition.width, "height": rendition.height}


class FieldPhotoChooser(AdminSnippetChooser):
    """The field itself: the chosen photograph, shown."""
    template_name = "core/admin/field_photo_chooser.html"
    js_constructor = "FieldPhotoChooser"
    classname = "snippet-chooser field-photo-chooser"

    def get_value_data_from_instance(self, instance):
        data = super().get_value_data_from_instance(instance)
        data["preview"] = thumbnail(instance)
        return data

    def get_context(self, name, value_data, attrs):
        context = super().get_context(name, value_data, attrs)
        context["preview"] = value_data.get("preview", {})
        return context

    @property
    def media(self):
        return super().media + forms.Media(js=[static("core/js/field-photo-chooser.js")])


class ChosenPhotoMixin:
    """What comes back when someone picks, so the field can draw it without a reload.

    On both views. The single and the multiple chooser answer through the same method but are
    separate classes, and overriding only the single one left every photograph added through
    the multi-select tick boxes -- which is how an album is actually filled -- showing a
    broken image until the page was reloaded.
    """

    def get_chosen_response_data(self, item):
        data = super().get_chosen_response_data(item)
        data["preview"] = thumbnail(item)
        return data


class PhotoChosenView(ChosenPhotoMixin, SnippetChosenView):
    pass


class PhotoChosenMultipleView(ChosenPhotoMixin, SnippetChosenMultipleView):
    def get_objects(self, pks):
        return super().get_objects(pks).select_related("image")


class ThumbnailColumn(Column):
    """``cell_template_name`` is a class attribute on Wagtail's columns, not a constructor
    argument: passing it raises ``unexpected keyword argument``. Hence a class per cell."""
    cell_template_name = "core/admin/chooser_thumbnail.html"


class StateColumn(Column):
    cell_template_name = "core/admin/chooser_state.html"


class PhotoChooseMixin:
    """The rows in the modal."""

    #: Only to wrap the table in a class the stylesheet can reach. See the template.
    results_template_name = "core/admin/chooser_results.html"

    def get_object_list(self):
        return super().get_object_list().select_related("image", "category")

    @property
    def columns(self):
        return [
            ThumbnailColumn("image", label=_("Photograph")),
            self.title_column,
            Column("category", label=_("Category")),
            StateColumn("visibility_state", label=_("State")),
        ]


class PhotoChooseView(PhotoChooseMixin, ChooseView):
    pass


class PhotoChooseResultsView(PhotoChooseMixin, ChooseResultsView):
    pass


class FieldPhotoChooserViewSet(SnippetChooserViewSet):
    icon = "image"
    choose_view_class = PhotoChooseView
    choose_results_view_class = PhotoChooseResultsView
    chosen_view_class = PhotoChosenView
    chosen_multiple_view_class = PhotoChosenMultipleView

    @cached_property
    def widget_class(self):
        """Overridden, not set through ``base_widget_class``.

        ``SnippetChooserViewSet`` builds its widget itself and never consults that attribute,
        so setting it would look right and do nothing. A test pins this, because the day
        Wagtail starts honouring it is not the day anyone will think to check here.
        """
        return FieldPhotoChooser(model=self.model, icon=self.icon)
