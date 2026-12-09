from django.http import Http404

from catalog import preview
from core import indexing


class RobotsHeaderMiddleware:
    """Every response from a host that is not in INDEXABLE_HOSTS tells search engines to stay away."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not indexing.is_indexable(request):
            response["X-Robots-Tag"] = indexing.NOINDEX
        return response


class DraftAccessMiddleware:
    """?draft=1 on any public URL is for signed-in Wagtail users only: everyone else gets a 404.

    One rule for every page type, present and future, whether or not the page has draft copy. The
    Wagtail admin (/admin/) is left alone: it has its own sign-in. Must come after the authentication
    middleware, which sets request.user."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (request.GET.get("draft") == "1" and not request.path.startswith("/admin/")
                and not preview.may_preview(request)):
            raise Http404
        return self.get_response(request)
