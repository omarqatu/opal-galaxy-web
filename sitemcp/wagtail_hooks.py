"""Where the batch pages hang in the Wagtail admin.

They sit under the existing Field gallery menu rather than becoming a new top-level area: an
editor uploading photographs is doing gallery work, not "MCP" work, and the menu should say so.
"""
import django_filters
from django.urls import path, reverse
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.filters import DateRangePickerWidget, WagtailFilterSet
from wagtail.admin.menu import MenuItem
from wagtail.admin.viewsets.model import ModelViewSet

from . import oauth_views, views
from .models import PublicationRecord, UnpublicationRecord


@hooks.register("register_admin_urls")
def batch_urls():
    return [
        path("field-gallery/batch/new/", views.new_batch, name="sitemcp_new_batch"),
        path("field-gallery/batch/", views.batch_list, name="sitemcp_batches"),
        path("field-gallery/batch/<uuid:batch_uuid>/", views.upload, name="sitemcp_upload"),
        path("field-gallery/batch/<uuid:batch_uuid>/file/", views.upload_file,
             name="sitemcp_upload_file"),
        path("field-gallery/batch/<uuid:batch_uuid>/review/", views.review, name="sitemcp_review"),
        path("field-gallery/batch/<uuid:batch_uuid>/item/<uuid:item_uuid>/file/", views.item_file,
             name="sitemcp_item_file"),
        # The consent page lives in the admin so that granting access means being signed in as the
        # account whose permissions the token will carry.
        path("mcp/authorize/", oauth_views.authorize, name="sitemcp_oauth_authorize"),
        path("mcp/connections/", views.connections, name="sitemcp_connections"),
    ]


@hooks.register("register_permissions")
def mcp_permissions():
    """Put the revocation permission in the group editor.

    Wagtail shows only permissions a hook registers, and nothing registers this one: AccessToken
    has no viewset. Without this it would exist in the database and be ungrantable through the
    admin, which is the same as not existing.
    """
    from django.contrib.auth.models import Permission
    return Permission.objects.filter(content_type__app_label="sitemcp",
                                     codename="revoke_mcp_tokens")


@hooks.register("register_log_actions")
def mcp_log_actions(actions):
    actions.register_action("sitemcp.revoke_tokens", _("Revoke MCP connections"),
                            _("Revoked MCP connections"))
    # Album management over MCP. Each entry's data carries the OAuth client and, for
    # publication, the request it was executed from; see sitemcp.albums.audit_data.
    for action, label, message in (
            ("opal.album.create", _("Create album (MCP)"), _("Created the album through MCP")),
            ("opal.album.update", _("Edit album (MCP)"), _("Edited the album draft through MCP")),
            ("opal.album.add_photos", _("Add photographs to album (MCP)"),
             _("Added photographs to the album draft through MCP")),
            ("opal.album.remove_photos", _("Remove photographs from album (MCP)"),
             _("Removed photographs from the album draft through MCP")),
            ("opal.album.reorder", _("Reorder album (MCP)"),
             _("Reordered the album draft through MCP")),
            ("opal.album.set_cover", _("Set album cover (MCP)"),
             _("Chose the album draft's cover through MCP")),
            ("opal.album.publish", _("Publish album (MCP)"),
             _("Published the album through MCP")),
            ("opal.album.unpublish", _("Unpublish album (MCP)"),
             _("Unpublished the album through MCP")),
            ("opal.photo.placed", _("Add to media library (MCP)"),
             _("Added an uploaded photograph to the media library, unapproved")),
            ("opal.photo.approve_with_album", _("Approve with album (MCP)"),
             _("Approved the photograph as part of publishing an album through MCP")),
            ("opal.photo.feed_show", _("Show in gallery feed (MCP)"),
             _("Gave the photograph its own card in the gallery feed through MCP")),
            ("opal.photo.feed_hide", _("Hide from gallery feed (MCP)"),
             _("Took the photograph's own card out of the gallery feed through MCP"))):
        actions.register_action(action, label, message)


@hooks.register("register_admin_menu_item")
def connections_menu_item():
    item = MenuItem(_("MCP connections"), reverse("sitemcp_connections"),
                    icon_name="link", order=163)
    item.is_shown = lambda request: views.can_revoke_tokens(request.user)
    return item


@hooks.register("register_admin_menu_item")
def batches_menu_item():
    item = MenuItem(_("Upload batches"), reverse("sitemcp_batches"),
                    icon_name="upload", order=161)
    item.is_shown = lambda request: views.can_upload(request.user)
    return item


# ---------------------------------------------------------------- the audit trail
class PublicationRecordFilterSet(WagtailFilterSet):
    approved_at = django_filters.DateFromToRangeFilter(label="Published",
                                                        widget=DateRangePickerWidget)

    class Meta:
        model = PublicationRecord
        fields = ["approved_at", "channel", "independently_verified_approval"]


class PublicationRecordViewSet(ModelViewSet):
    """What was published, by whom, through which route, and what the server actually verified.

    Read-only for everyone, superusers included. The point of a permanent record is that it cannot
    be tidied up afterwards, and an admin screen that could edit it would not be one.
    """

    model = PublicationRecord
    icon = "history"
    menu_label = "Publication records"
    menu_order = 162
    add_to_admin_menu = True
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []
    filterset_class = PublicationRecordFilterSet
    list_display = ["approved_at", "original_name", "approved_by_username", "channel",
                    "independently_verified_approval", "oauth_client_name"]
    list_export = ["approved_at", "original_name", "approved_by_username", "channel",
                   "approval_mechanism", "independently_verified_approval", "oauth_client_id",
                   "oauth_client_name", "publication_request_uuid", "batch_uuid", "item_uuid",
                   "photo_pk", "sha256", "metadata_fingerprint", "publication_settings",
                   "privacy_notice_version", "privacy_confirmed_at",
                   "privacy_confirmed_by_username", "metadata_source", "published_metadata",
                   "outcome"]
    export_filename = "opal-publication-records"
    search_fields = ["original_name", "approved_by_username", "batch_title"]
    search_backend_name = None
    list_per_page = 50

    @property
    def permission_policy(self):
        # Imported here rather than at module level: core.wagtail_hooks imports this app's models,
        # so a top-level import closes a circle during app loading.
        from core.wagtail_hooks import ReadOnlyPolicy
        return ReadOnlyPolicy(self.model)


@hooks.register("register_admin_viewset")
def publication_record_viewset():
    return PublicationRecordViewSet("publication_records")


class UnpublicationRecordFilterSet(WagtailFilterSet):
    unpublished_at = django_filters.DateFromToRangeFilter(label="Unpublished",
                                                          widget=DateRangePickerWidget)

    class Meta:
        model = UnpublicationRecord
        fields = ["unpublished_at", "channel", "outcome"]


class UnpublicationRecordViewSet(ModelViewSet):
    """Who took a photograph off the public gallery, when, and through which connection.

    Read-only for everyone, superusers included, for the same reason the publication records are:
    a record that could be tidied up afterwards would not be a record. It sits beside them rather
    than inside them -- "this was published on the 3rd" and "this came down on the 9th" are both
    true, and a single table that overwrote the first with the second would lose the half of the
    history that is usually the one being asked about.
    """

    model = UnpublicationRecord
    icon = "history"
    menu_label = "Unpublication records"
    menu_order = 163
    add_to_admin_menu = True
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []
    filterset_class = UnpublicationRecordFilterSet
    list_display = ["unpublished_at", "photo_pk", "title_en", "unpublished_by_username",
                    "channel", "outcome", "oauth_client_name"]
    list_export = ["unpublished_at", "photo_pk", "image_id", "title_en", "title_ar",
                   "category_slug", "unpublished_by_username", "channel", "outcome",
                   "previous_approved_for_publication", "new_approved_for_publication",
                   "previous_publication_settings", "was_featured", "was_on_homepage",
                   "approval_mechanism", "independently_verified_approval", "oauth_client_id",
                   "oauth_client_name", "unpublication_request_uuid", "prepared_fingerprint",
                   "executed_fingerprint"]
    export_filename = "opal-unpublication-records"
    search_fields = ["title_en", "title_ar", "unpublished_by_username"]
    search_backend_name = None
    list_per_page = 50

    @property
    def permission_policy(self):
        from core.wagtail_hooks import ReadOnlyPolicy
        return ReadOnlyPolicy(self.model)


@hooks.register("register_admin_viewset")
def unpublication_record_viewset():
    return UnpublicationRecordViewSet("unpublication_records")
