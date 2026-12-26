"""Read-only Wagtail views of the Content MCP records.

Read-only for everyone, superusers included, as the gallery's publication records are: a record
that could be edited afterwards would not be a record. Viewing needs the model's own ``view``
permission (or superuser), so an account without it sees neither the menu item nor the pages.

These records cover what was done **through Content MCP** only. Edits made directly in the
Wagtail admin are recorded by Wagtail's own history and are not mirrored here.
"""
from wagtail import hooks
from wagtail.admin.viewsets.base import ViewSetGroup
from wagtail.admin.viewsets.model import ModelViewSet

from .models import ContentBatch, ContentChange, ContentOperation, TechnicalSource


class _ReadOnly(ModelViewSet):
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []
    search_backend_name = None
    list_per_page = 50

    @property
    def permission_policy(self):
        from core.wagtail_hooks import ReadOnlyPolicy
        return ReadOnlyPolicy(self.model)


class ContentOperationViewSet(_ReadOnly):
    model = ContentOperation
    icon = "history"
    menu_label = "Publications and restorations"
    list_display = ["reference", "operation", "state", "username", "oauth_client_name", "created",
                    "executed_at"]
    list_filter = ["operation", "state"]
    search_fields = ["reference", "username"]
    inspect_view_fields = ["reference", "operation", "policy", "state", "batch", "restores",
                           "username", "oauth_client_id", "oauth_client_name", "channel",
                           "approval_mechanism", "created", "expires", "executed_at", "failure",
                           "summary", "result"]


class ContentChangeViewSet(_ReadOnly):
    model = ContentChange
    icon = "edit"
    menu_label = "Content proposals"
    list_display = ["resource_id", "field", "status", "batch", "created_by_username", "created"]
    list_filter = ["status", "resource_type"]
    search_fields = ["resource_id", "field"]


class ContentBatchViewSet(_ReadOnly):
    model = ContentBatch
    icon = "folder-open-inverse"
    menu_label = "Content batches"
    list_display = ["reference", "title", "status", "created_by_username", "created"]
    search_fields = ["reference", "title"]


class TechnicalSourceViewSet(_ReadOnly):
    model = TechnicalSource
    icon = "doc-full"
    menu_label = "Technical sources"
    list_display = ["reference", "title", "category_slug", "brand_slug", "status",
                    "recorded_by_username", "created"]
    list_filter = ["status", "document_type"]
    search_fields = ["reference", "title", "manufacturer", "models_covered"]


class ContentRecordsGroup(ViewSetGroup):
    menu_label = "Content MCP"
    menu_icon = "clipboard-list"
    menu_order = 164
    items = (ContentOperationViewSet("content_operations"),
             ContentChangeViewSet("content_changes"),
             ContentBatchViewSet("content_batches"),
             TechnicalSourceViewSet("technical_sources"))


@hooks.register("register_admin_viewset")
def content_records():
    return ContentRecordsGroup()
