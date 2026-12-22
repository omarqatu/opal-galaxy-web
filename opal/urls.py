from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.urls import include, path, re_path
from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls
from wagtail.documents import urls as wagtaildocs_urls

from core import video, views

urlpatterns = [
    path("admin/", include(wagtailadmin_urls)),
    path("documents/", include(wagtaildocs_urls)),
    path("quote/", views.quote_submit, name="quote_submit"),
    path("api/click-log/", views.click_log, name="click_log"),
    path("robots.txt", views.robots_txt),
    path("sitemap.xml", views.sitemap_xml),
    path("health", views.health),
    # The home page brand video: only the published assets, with byte-range support (core/video.py).
    path("video/<int:pk>/<str:filename>", video.brand_video, name="brand_video"),
    # Media is small (a few dozen photos), so Django serves it directly; see views.media for the rules.
    re_path(r"^media/(?P<path>.*)$", views.media),
]
urlpatterns += i18n_patterns(
    path("styleguide/", views.styleguide, name="styleguide"),  # staging only (404 when indexed)
    path("", include(wagtail_urls)),
    prefix_default_language=False,
)

handler500 = "core.views.server_error"
