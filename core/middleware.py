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
