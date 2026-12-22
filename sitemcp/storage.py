"""Private storage for photographs that have not been published.

Pending originals live under DATA_DIR/private/batches/<batch-uuid>/, which is **outside
MEDIA_ROOT**. That is the whole point: core.views.media serves MEDIA_ROOT, and Wagtail builds
renditions from files it knows about. A file here is reachable through exactly one view, which
checks the signed-in user, and through nothing else. No URL, no rendition, no sitemap, no search.

Preparation happens on the way in, once:

* the bytes are decoded as an image, so a file that merely claims to be a JPEG is refused;
* EXIF orientation is applied to the pixels, so what the reviewer sees is what gets published;
* every other piece of metadata -- EXIF, GPS, maker notes, colour profiles, comments -- is dropped
  by copying the pixels into a new image rather than by deleting the tags we happen to know about.

The last point matters more than it looks. A photograph taken on a phone at a customer's premises
carries the coordinates of those premises. Stripping tags by name leaves whatever the next camera
firmware invents; starting from a blank image leaves nothing.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import shutil
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError

#: Formats accepted on upload, mapped to the extension stored. Wagtail handles these natively.
ALLOWED_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}

#: A defence against decompression bombs: a 100-megapixel image is not a field photograph.
MAX_PIXELS = 100_000_000

#: Largest accepted upload. Matches what a modern phone produces with room to spare.
MAX_BYTES = 25 * 1024 * 1024

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def private_root() -> Path:
    return Path(settings.DATA_DIR) / "private" / "batches"


def batch_dir(batch_uuid, *, create: bool = False) -> Path:
    path = private_root() / str(batch_uuid)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def item_path(batch_uuid, stored_name: str) -> Path:
    """The path of one stored file, refusing anything that tries to leave its batch directory."""
    directory = batch_dir(batch_uuid)
    candidate = (directory / stored_name).resolve()
    if not str(candidate).startswith(str(directory.resolve()) + "/"):
        raise ValidationError("Invalid stored file name.")
    return candidate


def open_item(batch_uuid, stored_name: str):
    return open(item_path(batch_uuid, stored_name), "rb")


def safe_name(name: str) -> str:
    cleaned = _SAFE_NAME.sub("-", Path(name or "photo").name).strip("-.") or "photo"
    return cleaned[:120]


def prepare(uploaded, batch_uuid) -> dict:
    """Validate, normalise and store one uploaded photograph.

    Returns what PhotoBatchItem needs: stored_name, sha256, dimensions, byte size, content type.
    Raises ValidationError with a message meant for the person who uploaded the file.
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    if uploaded.size > MAX_BYTES:
        raise ValidationError(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    if not uploaded.size:
        raise ValidationError("The file is empty.")

    uploaded.seek(0)
    try:
        with Image.open(uploaded) as probe:
            image_format = (probe.format or "").upper()
            width, height = probe.size
            if image_format not in ALLOWED_FORMATS:
                raise ValidationError(
                    f"{image_format or 'This file'} is not an accepted photograph format. "
                    f"Use JPEG, PNG or WebP.")
            if width * height > MAX_PIXELS:
                raise ValidationError("The photograph is too large to process.")
            probe.load()
            oriented = ImageOps.exif_transpose(probe)
            if oriented.mode not in ("RGB", "L"):
                oriented = oriented.convert("RGB")
            # A new image, pixels only: nothing of the original's metadata comes with it.
            clean = Image.new(oriented.mode, oriented.size)
            clean.paste(oriented)
    except UnidentifiedImageError:
        raise ValidationError("This file is not a photograph.") from None
    except OSError as problem:
        raise ValidationError(f"The photograph could not be read: {problem}") from None

    extension = ALLOWED_FORMATS[image_format]
    stored_name = f"{secrets.token_hex(8)}{extension}"
    directory = batch_dir(batch_uuid, create=True)
    destination = directory / stored_name

    save_format = "JPEG" if extension == ".jpg" else image_format
    options = {"quality": 92, "optimize": True} if save_format == "JPEG" else {}
    stored_width, stored_height = clean.size
    try:
        clean.save(destination, format=save_format, **options)
    finally:
        clean.close()

    digest = hashlib.sha256()
    with open(destination, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)

    return {
        "stored_name": stored_name,
        "sha256": digest.hexdigest(),
        # The stored size, not the uploaded one: a rotated photograph has swapped them.
        "width": stored_width,
        "height": stored_height,
        "byte_size": destination.stat().st_size,
        "content_type": {"JPEG": "image/jpeg", "PNG": "image/png",
                         "WEBP": "image/webp"}[image_format],
    }


def discard(batch_uuid, stored_name: str) -> None:
    """Remove one stored file. Missing is fine; the goal is that it is gone."""
    try:
        item_path(batch_uuid, stored_name).unlink(missing_ok=True)
    except (ValidationError, OSError):
        pass


def discard_batch(batch_uuid) -> None:
    shutil.rmtree(batch_dir(batch_uuid), ignore_errors=True)
