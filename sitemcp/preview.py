"""Downscaled previews of photographs that are still private.

This is the module that hands an unpublished photograph of a customer's premises to whichever
model is on the other end of the MCP connection. Everything here follows from taking that
seriously:

* It is **off unless OPAL_MCP_IMAGE_PREVIEW_ENABLED is on**. Sending a private photograph to an
  external AI client is external processing, and no default may grant that.
* The original is never returned. A preview is re-encoded from the pixels at a bounded edge
  length, so what leaves is a small JPEG and not the file a phone produced.
* Nothing of the original's metadata survives, because nothing is copied: the pixels are pasted
  into a new image, exactly as :mod:`sitemcp.storage` does on the way in. EXIF, GPS, maker notes
  and colour profiles have no route through here even if a file somehow arrived carrying them.
* No preview gets a URL. The bytes go back inside the JSON-RPC response and nowhere else -- there
  is no cache, no temporary file and no public path.
* The bytes are never logged. Not at debug level, not in an exception message, not anywhere.
"""
from __future__ import annotations

import base64
import io
from pathlib import Path

from django.conf import settings

#: The default longest edge. Enough for a model to describe a photograph; nowhere near enough to
#: be a substitute for the original.
DEFAULT_MAX_EDGE = 1280
#: What a caller may ask for. A free-form number would let a caller ask for the original back by
#: naming a big enough edge, so the choice is from a list.
SIZES = {"small": 512, "medium": 896, "large": DEFAULT_MAX_EDGE}
MAX_EDGE = DEFAULT_MAX_EDGE

#: Largest encoded preview, before base64. Past this the quality is stepped down rather than the
#: response being allowed to grow without limit: some clients drop an oversized message silently,
#: and a silently dropped image reads as a broken server.
MAX_PREVIEW_BYTES = 1_200_000
QUALITY_STEPS = (82, 70, 58, 45)


class PreviewNotAuthorised(RuntimeError):
    """OPAL_MCP_IMAGE_PREVIEW_ENABLED is off, so no private photograph leaves this server."""


class PreviewUnavailable(RuntimeError):
    """The stored file is gone or unreadable. Said without naming a filesystem path."""


def enabled() -> bool:
    return bool(getattr(settings, "OPAL_MCP_IMAGE_PREVIEW_ENABLED", False))


def max_edge_for(size: str | None) -> int:
    if not size:
        return DEFAULT_MAX_EDGE
    try:
        return SIZES[str(size).strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown preview size {size!r}. One of: {', '.join(sorted(SIZES))}.") from None


def render(source, *, max_edge: int = DEFAULT_MAX_EDGE) -> dict:
    """A JPEG preview of one photograph.

    ``source`` is either a filesystem path -- a pending original in private storage -- or an open
    binary file, which is how a *published* photograph arrives: it lives in Wagtail Images, under
    MEDIA_ROOT, and is reached through Django's storage rather than by assembling a path. Both go
    through the same re-encoding, so there is one answer to "what leaves this server", and a
    published photograph is no more able to carry EXIF or GPS out than a pending one.

    Returns the base64 data, its media type, and the preview's own dimensions. Raises
    PreviewUnavailable if the file is not there; the caller turns that into a message that does
    not mention where "there" is.
    """
    from PIL import Image, UnidentifiedImageError

    max_edge = max(1, min(int(max_edge), MAX_EDGE))
    try:
        with Image.open(source) as original:
            original.load()
            # Pixels only, into a blank image: the same reason storage.prepare does it. Stored
            # files are already clean, and this makes that independent of their staying clean.
            flat = original.convert("RGB")
            clean = Image.new("RGB", flat.size)
            clean.paste(flat)
    except (FileNotFoundError, IsADirectoryError):
        # Said differently for the two sources, because they fail for different reasons and a
        # person reading the chat has to know which: a pending original is swept up by the
        # scheduled cleanup, a published photograph's file is not and its absence is a fault.
        raise PreviewUnavailable(
            "The photograph is no longer in private storage." if isinstance(source, (str, Path))
            else "The photograph's image file could not be found in storage.") from None
    except ValueError:
        # Django's storage raises this for a file reference with nothing behind it.
        raise PreviewUnavailable("The photograph has no readable image file.") from None
    except (UnidentifiedImageError, OSError):
        raise PreviewUnavailable("The photograph could not be read.") from None

    width, height = clean.size
    if max(width, height) > max_edge:
        scale = max_edge / max(width, height)
        clean = clean.resize((max(1, round(width * scale)), max(1, round(height * scale))),
                             Image.LANCZOS)

    data = b""
    for quality in QUALITY_STEPS:
        buffer = io.BytesIO()
        # No exif= argument, no icc_profile=: a new image has neither, and naming them here would
        # be the one place a future edit could reintroduce them.
        clean.save(buffer, format="JPEG", quality=quality, optimize=True)
        data = buffer.getvalue()
        if len(data) <= MAX_PREVIEW_BYTES:
            break
    preview_width, preview_height = clean.size
    clean.close()

    return {
        "data": base64.b64encode(data).decode("ascii"),
        "media_type": "image/jpeg",
        "width": preview_width,
        "height": preview_height,
        "bytes": len(data),
    }
