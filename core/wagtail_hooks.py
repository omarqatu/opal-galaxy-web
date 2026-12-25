import django_filters
from wagtail.snippets.models import register_snippet
from django import forms
from django.db.models import F
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import path, reverse
from wagtail import hooks
from wagtail.admin.filters import DateRangePickerWidget, WagtailFilterSet
from wagtail.admin.menu import MenuItem
from wagtail.admin.ui.components import Component
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.permission_policies import ModelPermissionPolicy
from wagtail.images.permissions import permission_policy as image_permissions
from wagtail.snippets.bulk_actions.snippet_bulk_action import SnippetBulkAction
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .choosers import FieldPhotoChooserViewSet
from .models import ClickLog, ContactNumbers, FieldPhoto, GalleryCategory, Lead, field_gallery_collection


class FieldPhotoViewSet(SnippetViewSet):
    model = FieldPhoto
    #: A photograph is not its title. Both halves of the chooser show the picture.
    chooser_viewset_class = FieldPhotoChooserViewSet

    icon = "image"
    menu_label = "Photos"
    list_display = ["thumbnail", "__str__", "category", "visibility_state",
                    "replacement_state", "approved_for_publication", "show_in_feed", "featured",
                    "show_on_homepage", "created"]
    list_filter = ["category", "approved_for_publication", "show_in_feed", "featured",
                   "show_on_homepage"]
    search_fields = ["title_en", "title_ar", "caption_en", "caption_ar", "alt_en", "alt_ar", "image__title"]
    list_per_page = 50
    ordering = [F("sort_order").asc(nulls_last=True), "-created", "-pk"]

    def get_queryset(self, request):
        return FieldPhoto.objects.select_related("image", "category").prefetch_related("image__renditions")


class GalleryCategoryViewSet(SnippetViewSet):
    model = GalleryCategory
    icon = "tag"
    menu_label = "Categories"
    list_display = ["name_en", "name_ar", "slug", "sort_order"]


class FieldGalleryGroup(SnippetViewSetGroup):
    """One admin area for the field gallery: photos and their categories."""
    items = (FieldPhotoViewSet, GalleryCategoryViewSet)
    menu_icon = "image"
    menu_label = "Field gallery"
    menu_name = "field-gallery"
    menu_order = 160

    def get_submenu_items(self):
        upload = MenuItem("Upload photos", reverse("field_gallery_upload"), icon_name="upload", order=0)
        upload.is_shown = lambda request: can_upload_field_photos(request.user)
        return [upload] + super().get_submenu_items()


register_snippet(FieldGalleryGroup)


# ---------------------------------------------------------------- bulk upload
def can_upload_field_photos(user):
    return user.has_perm("core.add_fieldphoto") and image_permissions.user_has_permission(user, "add")


def upload_field_photos(request):
    """Open Wagtail's own multi-file image upload, pointed at the Field gallery collection.

    Each image saved into that collection gets an unapproved field photo (see models.photo_for_uploaded_image),
    so file validation, size limits, duplicate detection and storage are all Wagtail's.
    """
    from django.core.exceptions import PermissionDenied
    if not can_upload_field_photos(request.user):
        raise PermissionDenied
    collection = field_gallery_collection(create=True)
    return redirect(f"{reverse('wagtailimages:add_multiple')}?collection_id={collection.pk}")


def _only_authority_is_the_gallery(user) -> bool:
    """Whether every page right this account has comes from a gallery group.

    Someone who is also in Editors or Moderators has authority over the page tree from
    somewhere else, and this must not take it away from them. The question is only about an
    account whose *entire* reason for being able to touch a page is the gallery grant.
    """
    from django.contrib.auth.models import Group
    from wagtail.models import GroupPagePermission

    from .permissions import EDITOR, PUBLISHER

    if user.is_superuser:
        return False
    theirs = set(user.groups.values_list("pk", flat=True))
    if not theirs:
        return False
    gallery = set(Group.objects.filter(name__in=(EDITOR, PUBLISHER))
                  .values_list("pk", flat=True))
    if not (theirs & gallery):
        return False
    from_elsewhere = (GroupPagePermission.objects
                      .filter(group__pk__in=theirs - gallery).exists())
    return not from_elsewhere


def _refuse_unless_an_album(request, page):
    """Wagtail page rights cover the page they are attached to, not only its children.

    The gallery roles' rows hang off the gallery page, because that is how a permission
    reaches albums that do not exist yet. The cost is that the same rows let them edit -- and
    a publisher publish -- the gallery page itself, which is ordinary editorial content with
    nothing to do with albums. Wagtail has no "descendants only" permission, so the line is
    drawn here instead, on the way in, for GET and POST alike.
    """
    from django.core.exceptions import PermissionDenied

    from .permissions import EDITABLE_PAGE_TYPES

    label = f"{page.specific_class._meta.app_label}.{page.specific_class.__name__}"
    if label in EDITABLE_PAGE_TYPES:
        return None
    if _only_authority_is_the_gallery(request.user):
        raise PermissionDenied(
            "A gallery role may only work on album pages. This page is not one.")
    return None


@hooks.register("before_edit_page")
def gallery_roles_stay_in_the_gallery(request, page):
    return _refuse_unless_an_album(request, page)


@hooks.register("before_publish_page")
def gallery_roles_publish_albums_only(request, page):
    return _refuse_unless_an_album(request, page)


@hooks.register("before_unpublish_page")
def gallery_roles_unpublish_albums_only(request, page):
    return _refuse_unless_an_album(request, page)


@hooks.register("before_delete_page")
def gallery_roles_delete_albums_only(request, page):
    return _refuse_unless_an_album(request, page)


@hooks.register("insert_global_admin_css")
def field_gallery_admin_css():
    """Styling for the album editor and the photograph chooser."""
    from django.templatetags.static import static
    from django.utils.html import format_html
    return format_html('<link rel="stylesheet" href="{}">',
                       static("core/css/field-gallery-admin.css"))


@hooks.register("register_admin_urls")
def field_gallery_urls():
    return [path("field-gallery/upload/", upload_field_photos, name="field_gallery_upload")]


# ---------------------------------------------------------------- bulk actions on the photo listing
class FieldPhotoBulkAction(SnippetBulkAction):
    """Base for actions on selected field photos. Subclasses set `values` or override values_for()."""
    models = [FieldPhoto]
    template_name = "core/admin/field_photo_bulk_action.html"
    permission = "core.change_fieldphoto"
    values = {}
    question = ""
    done = ""

    def check_perm(self, photo):
        return self.request.user.has_perm(self.permission)

    def values_for(self):
        return self.values

    def get_execution_context(self):
        return {**super().get_execution_context(), "values": self.values_for()}

    def get_context_data(self, **kwargs):
        return super().get_context_data(question=self.question, action_label=self.display_name, **kwargs)

    @classmethod
    def execute_action(cls, objects, values=None, **kwargs):
        return FieldPhoto.objects.filter(pk__in=[p.pk for p in objects]).update(**values), 0

    def get_success_message(self, num_parent_objects, num_child_objects):
        return f"{num_parent_objects} {self.done}"


class ApproveBulkAction(FieldPhotoBulkAction):
    display_name = "Approve"
    action_type = "approve"
    aria_label = "Approve the selected photos for publication"
    action_priority = 10
    permission = "core.approve_fieldphoto"
    values = {"approved_for_publication": True}
    question = ("Approve these photos for publication? Check first that none shows an identifiable face or "
                "vehicle number plate without permission or redaction.")
    done = "photo(s) approved for publication."


class WithdrawBulkAction(FieldPhotoBulkAction):
    display_name = "Withdraw approval"
    action_type = "withdraw"
    aria_label = "Withdraw the approval of the selected photos"
    action_priority = 11
    permission = "core.approve_fieldphoto"
    values = {"approved_for_publication": False}
    question = "Withdraw approval? These photos leave the site at once; the records and files are kept."
    done = "photo(s) withdrawn from the site."


class PlacementBulkAction(FieldPhotoBulkAction):
    """A bulk action that changes what the public sees, so it stops at a published photograph.

    ``check_perm`` is asked per object, and the ones that fail are reported back as "not
    permitted" rather than silently skipped. The edit form refuses the same change one
    photograph at a time; without this the same account could make it twenty at a time from
    the listing, which is the kind of gap a permission audit is for.
    """

    def check_perm(self, obj):
        from .photo_guard import may_change
        return super().check_perm(obj) and may_change(obj, self.request.user)


class ShowOnHomeBulkAction(PlacementBulkAction):
    display_name = "Show on home"
    action_type = "home_on"
    aria_label = "Show the selected photos on the homepage"
    action_priority = 12
    values = {"show_on_homepage": True}
    question = "Mark these photos for the homepage? It shows up to eight approved photos, lowest homepage order first."
    done = "photo(s) marked for the homepage."


class HideFromHomeBulkAction(PlacementBulkAction):
    display_name = "Remove from home"
    action_type = "home_off"
    aria_label = "Remove the selected photos from the homepage"
    action_priority = 13
    values = {"show_on_homepage": False}
    question = "Remove these photos from the homepage? They stay in the gallery."
    done = "photo(s) removed from the homepage."


class CategoryForm(forms.Form):
    category = forms.ModelChoiceField(queryset=GalleryCategory.objects.all(), required=False,
                                      empty_label="No category", label="Category")


class SetCategoryBulkAction(PlacementBulkAction):
    display_name = "Set category"
    action_type = "set_category"
    aria_label = "Set the category of the selected photos"
    action_priority = 14
    form_class = CategoryForm
    question = "Choose the category for these photos."
    done = "photo(s) moved to the chosen category."

    def values_for(self):
        return {"category": self.cleaned_form.cleaned_data["category"]}


class ApplyReplacementBulkAction(FieldPhotoBulkAction):
    """Apply the replacement image waiting on a photo. The only way an approved file changes.

    A bulk action rather than a tick box on the edit form, because Wagtail gives it a
    confirmation screen listing exactly which photographs are about to change -- and "explicit
    approval" ought to look like somebody reading a list and pressing a button.
    """
    display_name = "Apply replacement image"
    action_type = "apply_replacement"
    aria_label = "Apply the replacement image waiting on the selected photos"
    action_priority = 15
    permission = "core.approve_fieldphoto"
    question = ("Apply the replacement images? Each photo will start showing its replacement at "
                "once. Check first that the new photograph shows no identifiable face or vehicle "
                "number plate without permission or redaction. The image being replaced is kept.")
    done = "photo(s) now show their replacement image."

    def check_perm(self, photo):
        return self.request.user.has_perm(self.permission) and photo.pending_image_id is not None

    @classmethod
    def execute_action(cls, objects, values=None, user=None, **kwargs):
        from .replacement import ReplacementError, apply_pending_replacement
        applied = 0
        for photo in objects:
            try:
                apply_pending_replacement(photo.pk, user)
            except (ReplacementError, PermissionDenied):
                continue              # nothing waiting, or no longer allowed: left untouched
            applied += 1
        return applied, 0

    def get_execution_context(self):
        return {**super().get_execution_context(), "user": self.request.user}


for _action in (ApproveBulkAction, WithdrawBulkAction, ShowOnHomeBulkAction, HideFromHomeBulkAction,
                SetCategoryBulkAction, ApplyReplacementBulkAction):
    hooks.register("register_bulk_action", _action)


@hooks.register("register_log_actions")
def gallery_log_actions(actions):
    from .replacement import LOG_ACTION
    actions.register_action(LOG_ACTION, "Apply replacement image",
                            "Replaced the image this photo shows")


# ---------------------------------------------------------------- contact settings on the dashboard
class ContactNumbersPanel(Component):
    """What the public site is showing right now as its contact details and today's hours, with one
    link into the settings. Read-only, and only an editor who may change them is offered the link."""
    name = "contact_numbers"
    order = 50

    def __init__(self, request):
        self.request = request

    def render_html(self, parent_context=None):
        contact = ContactNumbers.current(self.request)
        edit_url = ""
        if contact.site_id and self.request.user.has_perm("core.change_contactnumbers"):
            edit_url = reverse("wagtailsettings:edit", args=["core", "contactnumbers", contact.site_id])
        today = contact.today_hours()
        return render_to_string("core/admin/contact_numbers_panel.html", {
            "numbers": contact, "edit_url": edit_url, "today": today,
            "open_now": contact.open_now(), "next_opening": contact.next_opening(),
        })


@hooks.register("construct_homepage_panels")
def contact_numbers_panel(request, panels):
    panels.append(ContactNumbersPanel(request))


# ---------------------------------------------------------------- read-only listings
class ReadOnlyPolicy(ModelPermissionPolicy):
    """Records made by visitors: they can be listed, inspected and exported, never added, edited or
    deleted in the admin, by anyone (superusers included)."""

    def user_has_permission(self, user, action):
        return action == "view" and super().user_has_permission(user, action)

    def user_has_any_permission(self, user, actions):
        return any(self.user_has_permission(user, action) for action in actions)


class ClickLogFilterSet(WagtailFilterSet):
    created_at = django_filters.DateFromToRangeFilter(label="Date", widget=DateRangePickerWidget)
    utm_source = django_filters.CharFilter(label="Source (utm_source)", lookup_expr="icontains")
    utm_medium = django_filters.CharFilter(label="Medium (utm_medium)", lookup_expr="icontains")
    utm_campaign = django_filters.CharFilter(label="Campaign (utm_campaign)", lookup_expr="icontains")

    class Meta:
        model = ClickLog
        fields = ["created_at", "channel", "utm_source", "utm_medium", "utm_campaign"]


class ClickLogViewSet(ModelViewSet):
    model = ClickLog
    icon = "link-external"
    menu_label = "Click log"
    menu_order = 155
    add_to_admin_menu = True
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []          # there is no add or edit form: the policy below refuses both
    filterset_class = ClickLogFilterSet
    list_display = ["created_at", "channel", "ref_code", "page_url", "utm_source", "utm_medium", "utm_campaign", "ip"]
    list_export = ["created_at", "channel", "ref_code", "session_id", *ClickLog.ATTRIBUTION_FIELDS, "ip", "user_agent"]
    export_filename = "opal-click-log"
    search_fields = ["ref_code", "page_url", "utm_campaign"]
    search_backend_name = None   # plain database search; the table is not in the search index
    list_per_page = 50

    @property
    def permission_policy(self):
        return ReadOnlyPolicy(self.model)


@hooks.register("register_admin_viewset")
def click_log_viewset():
    return ClickLogViewSet("click_log")


class LeadFilterSet(WagtailFilterSet):
    created_at = django_filters.DateFromToRangeFilter(label="Date", widget=DateRangePickerWidget)
    utm_source = django_filters.CharFilter(label="Source (utm_source)", lookup_expr="icontains")
    utm_medium = django_filters.CharFilter(label="Medium (utm_medium)", lookup_expr="icontains")
    utm_campaign = django_filters.CharFilter(label="Campaign (utm_campaign)", lookup_expr="icontains")

    class Meta:
        model = Lead
        fields = ["created_at", "notification_status", "utm_source", "utm_medium", "utm_campaign"]


class LeadViewSet(ModelViewSet):
    """Requests from the quote form (the former "Quote requests" listing), read-only."""
    model = Lead
    icon = "mail"
    menu_label = "Leads"
    menu_order = 150
    add_to_admin_menu = True
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []
    filterset_class = LeadFilterSet
    list_display = ["created_at", "name", "phone", "product", "brand", "quantity", "emirate", "utm_source",
                    "notification_status"]
    list_export = ["created_at", "uuid", "name", "phone", "customer_type", "product", "brand", "page_product",
                   "page_brand", "quantity", "emirate", "installation", "notes", "language", "ref_code", "session_id",
                   *Lead.ATTRIBUTION_FIELDS, "ip", "user_agent", "notification_status", "notified_at"]
    export_filename = "opal-leads"
    search_fields = ["name", "phone", "notes", "ref_code"]
    search_backend_name = None
    list_per_page = 50

    @property
    def permission_policy(self):
        return ReadOnlyPolicy(self.model)


@hooks.register("register_admin_viewset")
def lead_viewset():
    return LeadViewSet("leads")
