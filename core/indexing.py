"""Which hosts search engines may index.

One rule for robots.txt, the X-Robots-Tag header and the robots meta tag: a request is indexable only
when its host is listed in INDEXABLE_HOSTS. Unset or empty means nothing is indexable (fails closed),
so staging, previews and any new domain stay out of search engines until they are named there.
"""
from django.conf import settings
from django.core.exceptions import DisallowedHost

NOINDEX = "noindex, nofollow"
# Never worth a crawler's time on the public site. /media/ is not here: pages need their images.
PRIVATE_PATHS = ("/admin/", "/django-admin/", "/documents/", "/quote/", "/api/", "/health",
                 "/styleguide/", "/ar/styleguide/")


def host_of(request):
    """The request's host, lower-case, without port or trailing dot. Empty when it is not an allowed host."""
    try:
        host = request.get_host()
    except DisallowedHost:
        return ""
    if host.startswith("["):                       # [IPv6]:port
        host = host.split("]")[0] + "]"
    else:
        host = host.split(":")[0]
    return host.lower().rstrip(".")


def is_indexable(request):
    host = host_of(request)
    return bool(host) and host in settings.INDEXABLE_HOSTS


def robots_txt(request):
    if not is_indexable(request):
        return "User-agent: *\nDisallow: /\n"
    lines = ["User-agent: *"] + [f"Disallow: {path}" for path in PRIVATE_PATHS]
    return "\n".join(lines) + f"\n\nSitemap: {settings.CANONICAL_BASE_URL}/sitemap.xml\n"
