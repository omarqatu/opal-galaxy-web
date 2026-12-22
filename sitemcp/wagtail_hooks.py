"""Where the batch pages hang in the Wagtail admin.

They sit under the existing Field gallery menu rather than becoming a new top-level area: an
editor uploading photographs is doing gallery work, not "MCP" work, and the menu should say so.
"""
from django.urls import path, reverse
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.menu import MenuItem

from . import oauth_views, views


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
    ]


@hooks.register("register_admin_menu_item")
def batches_menu_item():
    item = MenuItem(_("Upload batches"), reverse("sitemcp_batches"),
                    icon_name="upload", order=161)
    item.is_shown = lambda request: views.can_upload(request.user)
    return item
