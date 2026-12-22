"""Delivery of the home page's brand video, and nothing else.

Why a view of its own, next to the general ``/media/`` one:

* **Scope.** It hands out exactly the files the published home page points at — the two videos and
  their caption tracks — and 404s on every other document. A document id that is not on that short
  list, a file name that does not match the id, or a collection a visitor may not see, all stop here.
* **Byte ranges.** Browsers do not play a video they cannot seek in, and iOS Safari refuses a source
  that answers a ``Range`` request with the whole file. Neither Django's static serve (behind
  ``/media/``) nor Wagtail's document view answers 206, so this view does.
* **Caching.** Only these few public assets get a public lifetime; nothing else changes.

The file is streamed in blocks and is never read into memory whole.
"""
import mimetypes
import os
import re

from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotAllowed
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date


VIDEO_TYPE = "video/mp4"
CAPTIONS_TYPE = "text/vtt; charset=utf-8"
CACHE = "public, max-age=86400"
PRIVATE = "private, no-store"
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


# ------------------------------------------------------------------ helpers shared with the models
def video_url(document):
    """The address of one brand-video document, or an empty string when the field is empty."""
    if document is None:
        return ""
    return reverse("brand_video", args=[document.pk, document.filename])


def mmss(seconds):
    """46 → "0:46". Zero means "no length recorded", and the badge is left off."""
    seconds = int(seconds or 0)
    if seconds <= 0:
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


def media_problem(document, kind):
    """Why this document cannot be used, or None. The file itself is checked, not only its name:
    an .mp4 that is not an MP4 would fail in the browser, not in the admin."""
    if document is None:
        return None
    limit = 64 * 1024 * 1024 if kind == "video" else 512 * 1024
    name = (document.filename or "").lower()
    wanted = ".mp4" if kind == "video" else ".vtt"
    if not name.endswith(wanted):
        return f"This file is not a {wanted} file."
    try:
        size = document.file.size
        with document.file.open("rb") as handle:
            head = handle.read(64)
    except (OSError, ValueError):
        return "This file could not be read. Upload it again."
    if size > limit:
        return f"This file is {size // (1024 * 1024)} MB; the limit is {limit // (1024 * 1024)} MB."
    if kind == "video":
        # Every MP4 carries 'ftyp' as the type of its first box, four bytes in.
        if head[4:8] != b"ftyp":
            return "This is not an MP4 file, whatever its name says."
    elif not head.lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT"):
        return "A captions file must be WebVTT and start with the word WEBVTT."
    return None


# ------------------------------------------------------------------ what may be served
def _published_documents():
    """The assets of the published, switched-on home page: these, and only these, are public."""
    from .models import HomePage
    ids = set()
    for page in HomePage.objects.live().public().specific():
        if page.brand_video_ready:
            ids.update(doc.pk for doc in page.brand_video_documents())
    return ids


def _draft_documents(request):
    """The assets of a draft an editor is working on.

    Access follows Wagtail's own page permissions: a user may fetch a draft asset only if they may
    edit that very page. Holding admin access is not enough — a user who can only edit, say, the FAQ
    page has no business pulling an unpublished video off the home page.
    """
    from .models import HomePage
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated):
        return set()
    ids = set()
    for page in HomePage.objects.all().specific():
        if not page.permissions_for_user(user).can_edit():
            continue
        draft = page.get_latest_revision_as_object() if page.has_unpublished_changes else None
        if draft is not None and draft.video_enabled:
            ids.update(doc.pk for doc in draft.brand_video_documents())
    return ids


def _restricted(document):
    """Whether Wagtail privacy applies to this document's collection at all."""
    return bool(document.collection.get_view_restrictions())


def _readable(document, request):
    """Wagtail's own collection privacy, enforced here too: a visitor who does not satisfy every
    restriction on the collection does not get the file."""
    for restriction in document.collection.get_view_restrictions():
        if not restriction.accept_request(request):
            return False
    return True


# ------------------------------------------------------------------ byte ranges
def _resolve_range(header, size):
    """(start, end) for a single satisfiable range, "bad" when nothing can satisfy it, or None for
    "send the whole file" — which is the right answer for a missing, malformed or multi-part range."""
    if not header:
        return None
    match = _RANGE.match(header.strip())
    if not match:
        return None
    first, last = match.group(1), match.group(2)
    if not first and not last:
        return None
    if not first:                      # bytes=-500: the last 500 bytes
        length = int(last)
        if length == 0 or size == 0:
            return "bad"
        return max(0, size - length), size - 1
    start = int(first)
    end = size - 1 if not last else min(int(last), size - 1)
    if start >= size or start > end:   # beyond the end, or back to front
        return "bad"
    return start, end


class _Window:
    """A read-only window on an open file: the bytes of one range, handed out block by block."""

    def __init__(self, handle, start, length):
        self._handle, self._left = handle, length
        handle.seek(start)

    def read(self, size=-1):
        if self._left <= 0:
            return b""
        if size is None or size < 0 or size > self._left:
            size = self._left
        block = self._handle.read(size)
        self._left -= len(block)
        return block

    def close(self):
        self._handle.close()


def _content_type(filename):
    if filename.lower().endswith(".mp4"):
        return VIDEO_TYPE
    if filename.lower().endswith(".vtt"):
        return CAPTIONS_TYPE
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _common_headers(response, size, modified, public):
    """Public lifetime for genuinely public assets; everything whose availability depended on who
    was asking is marked private and never stored, and varies on the cookie so that no shared cache
    can hand one visitor's copy to the next."""
    response["Accept-Ranges"] = "bytes"
    response["Content-Length"] = str(size)
    if public:
        response["Cache-Control"] = CACHE
    else:
        response["Cache-Control"] = PRIVATE
        patch_vary_headers(response, ("Cookie",))   # added to whatever the middleware varies on
    if modified:
        response["Last-Modified"] = http_date(modified)
    return response


def brand_video(request, pk, filename):
    """One file of the home page's brand video, with byte-range support."""
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])

    from wagtail.documents import get_document_model
    published = _published_documents()
    if pk not in published and pk not in _draft_documents(request):
        raise Http404
    document = get_document_model().objects.filter(pk=pk).select_related("collection").first()
    # The name in the address must be the file's own: an id alone must not reach a different file.
    if document is None or document.filename != filename or not _readable(document, request):
        raise Http404
    # Public only when the asset is on the published page AND its collection is open to everyone.
    # A draft asset, or one behind a collection restriction, was served because of who asked.
    public = pk in published and not _restricted(document)

    try:
        size = document.file.size
        modified = os.path.getmtime(document.file.path) if hasattr(document.file, "path") else None
    except (OSError, ValueError, NotImplementedError):
        raise Http404
    content_type = _content_type(filename)
    wanted = _resolve_range(request.headers.get("Range"), size)

    if wanted == "bad":
        response = HttpResponse(status=416, content_type=content_type)
        response["Content-Range"] = f"bytes */{size}"
        response["Accept-Ranges"] = "bytes"
        if not public:
            response["Cache-Control"] = PRIVATE
            patch_vary_headers(response, ("Cookie",))
        return response

    if wanted is None:
        start, length, status = 0, size, 200
    else:
        start, end = wanted
        length, status = end - start + 1, 206

    if request.method == "HEAD":                 # headers only: nothing is opened, nothing is read
        response = HttpResponse(status=status, content_type=content_type)
    else:
        handle = document.file.open("rb")
        response = FileResponse(_Window(handle, start, length), status=status, content_type=content_type)
    _common_headers(response, length, modified, public)
    if status == 206:
        response["Content-Range"] = f"bytes {start}-{start + length - 1}/{size}"
    return response
