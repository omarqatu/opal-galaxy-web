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
from wagtail.admin.views.generic.chooser import CreateViewMixin, CreationFormMixin
from wagtail.snippets.views.chooser import (ChooseResultsView, ChooseView, SnippetCreateView,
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


# ---------------------------------------------------------------- uploading into an album
class PhotographUploadForm(forms.Form):
    """One photograph, uploaded from inside the album being built.

    A ``FieldPhoto`` has no file of its own: it is created by a signal when an image lands in
    the Field gallery collection (see ``core.models.photo_for_uploaded_image``). So this is a
    form over the *image*, and the photograph follows from it.

    The collection is not offered as a choice. A field photograph belongs in that one
    collection -- it is what the upload permission is checked against, what the MCP tools
    read, and what the signal watches -- so letting someone upload a field photograph
    somewhere else would produce an image with no photograph attached to it.

    The alt text is offered but not required, which is how the rest of the gallery works:
    photographs are uploaded in a batch and annotated after. It is offered *here* because this
    is the one moment the person has the photograph in front of them and knows what it shows.
    """
    file = forms.ImageField(label=_("Photograph"))
    alt_en = forms.CharField(label=_("Alt text (EN)"), max_length=200, required=False,
                             help_text=_("What the photograph shows, for someone who cannot "
                                         "see it. Can be written later."))
    alt_ar = forms.CharField(label=_("Alt text (AR)"), max_length=200, required=False)

    def save(self, user):
        """The image, then the photograph the signal made for it, with the text applied."""
        from django.db import transaction
        from wagtail.images import get_image_model

        from core.models import FieldPhoto, field_gallery_collection

        upload = self.cleaned_data["file"]
        with transaction.atomic():
            image = get_image_model()(
                title=upload.name,
                file=upload,
                collection=field_gallery_collection(create=True),
                uploaded_by_user=user,
            )
            image.full_clean()
            image.save()
            # The signal has created it by now. get() rather than get_or_create: if it is
            # missing something is wrong with the signal, and inventing a second route to
            # creating photographs is how the two drift apart.
            photo = FieldPhoto.objects.get(image=image)
            photo.alt_en = self.cleaned_data["alt_en"]
            photo.alt_ar = self.cleaned_data["alt_ar"]
            photo.save(update_fields=["alt_en", "alt_ar", "updated"])
        return photo


class PhotoCreationFormMixin(CreationFormMixin):
    #: The wording lives on the viewset, not here: ``ChooserViewSet`` passes its own labels
    #: into every view it constructs, so a label set on the mixin is overwritten on the way in.
    creation_tab_id = "upload"

    def get_creation_form_class(self):
        return PhotographUploadForm

    def get_creation_form_kwargs(self):
        kwargs = super().get_creation_form_kwargs()
        kwargs["prefix"] = "field-photo-upload"
        return kwargs

    def can_create(self):
        """The same question the Field gallery's own upload button asks.

        Not ``ModelPermissionPolicy(FieldPhoto)``, which would ask only for
        ``add_fieldphoto`` and let through an account with no right to put an image in the
        Field gallery collection -- and the image is the part that actually gets created.
        """
        from core.wagtail_hooks import can_upload_field_photos
        return can_upload_field_photos(self.request.user)


class PhotoUploadView(ChosenPhotoMixin, PhotoCreationFormMixin, SnippetCreateView):
    """``SnippetCreateView`` already wires the create form to the chosen response; this
    swaps in the upload form, and ``ChosenPhotoMixin`` puts the thumbnail in the answer so
    the new photograph draws immediately in the album."""

    def save_form(self, form):
        return form.save(self.request.user)



# ---------------------------------------------------------------- the rows in the modal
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


class PhotoChooseView(PhotoChooseMixin, PhotoCreationFormMixin, ChooseView):
    """The modal. ``PhotoCreationFormMixin`` is what puts the Upload tab on it:
    ``ChooseView`` already mixes in Wagtail's generic creation form, and this swaps
    the snippet's own form -- which has no file field -- for the upload one."""


class PhotoChooseResultsView(PhotoChooseMixin, ChooseResultsView):
    pass


class FieldPhotoChooserViewSet(SnippetChooserViewSet):
    icon = "image"
    #: "Create" is Wagtail's word and the wrong one here: nobody creates a photograph, they
    #: upload one, and the thing being uploaded is a file rather than a form full of fields.
    creation_tab_label = _("Upload a photograph")
    create_action_label = _("Upload")
    create_action_clicked_label = _("Uploading…")
    choose_view_class = PhotoChooseView
    choose_results_view_class = PhotoChooseResultsView
    chosen_view_class = PhotoChosenView
    chosen_multiple_view_class = PhotoChosenMultipleView
    create_view_class = PhotoUploadView

    @cached_property
    def widget_class(self):
        """Overridden, not set through ``base_widget_class``.

        ``SnippetChooserViewSet`` builds its widget itself and never consults that attribute,
        so setting it would look right and do nothing. A test pins this, because the day
        Wagtail starts honouring it is not the day anyone will think to check here.
        """
        return FieldPhotoChooser(model=self.model, icon=self.icon)
