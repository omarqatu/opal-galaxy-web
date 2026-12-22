"""Deterministic local redaction, and the measurement of what it disturbed.

Two things matter here and both are measured, not assumed:

* Everything inside a detected region, plus a safety margin, is destroyed.
* **Nothing outside those regions changes by a single value.** The comparison is
  made on the decoded arrays, before any JPEG or WebP encoding, because lossy
  recompression changes pixels everywhere and would hide a real defect.

EXIF orientation is applied before anything else. A model returns coordinates
for the image as displayed; if the file carries an orientation tag and we paint
on the undisplayed buffer, every box lands in the wrong place. That is a silent,
total failure, so it is handled first and tested.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter, ImageOps

Box = tuple[float, float, float, float]


@dataclass
class RedactionSettings:
    style: str = "solid"      # solid | pixelate | blur
    margin: float = 0.18      # fraction of the box's longer side
    min_margin_px: int = 12
    fill: tuple[int, int, int] = (32, 34, 38)
    pixelate_blocks: int = 8
    blur_radius_fraction: float = 0.25


def load_oriented(path) -> Image.Image:
    """Open an image as it is displayed, and drop every piece of metadata.

    ``exif_transpose`` rotates the pixels and removes the orientation tag;
    re-creating the image from its own data then leaves EXIF, GPS and any
    maker note behind entirely.
    """
    with Image.open(path) as handle:
        handle.load()
        oriented = ImageOps.exif_transpose(handle)
        if oriented.mode not in ("RGB", "L"):
            oriented = oriented.convert("RGB")
        clean = Image.new(oriented.mode, oriented.size)
        clean.putdata(list(oriented.getdata()))
        return clean


def expand(box: Box, settings: RedactionSettings, width: int, height: int) -> Box:
    x1, y1, x2, y2 = box
    longer = max(x2 - x1, y2 - y1)
    pad = max(longer * settings.margin, float(settings.min_margin_px))
    return (max(0.0, x1 - pad), max(0.0, y1 - pad),
            min(float(width), x2 + pad), min(float(height), y2 + pad))


def apply(image: Image.Image, boxes: list[Box],
          settings: RedactionSettings | None = None) -> tuple[Image.Image, np.ndarray, list[Box]]:
    """Return (redacted image, boolean mask of painted pixels, expanded boxes)."""
    settings = settings or RedactionSettings()
    width, height = image.size
    out = image.copy()
    mask = np.zeros((height, width), dtype=bool)
    expanded: list[Box] = []

    for box in boxes:
        grown = expand(box, settings, width, height)
        left, top = int(np.floor(grown[0])), int(np.floor(grown[1]))
        right, bottom = int(np.ceil(grown[2])), int(np.ceil(grown[3]))
        if right <= left or bottom <= top:
            continue
        expanded.append((float(left), float(top), float(right), float(bottom)))
        region_size = (right - left, bottom - top)

        if settings.style == "solid":
            patch = Image.new(out.mode, region_size,
                              settings.fill if out.mode == "RGB" else settings.fill[0])
        elif settings.style == "pixelate":
            crop = out.crop((left, top, right, bottom))
            blocks = max(1, settings.pixelate_blocks)
            small = crop.resize((max(1, region_size[0] // blocks),
                                max(1, region_size[1] // blocks)), Image.BILINEAR)
            patch = small.resize(region_size, Image.NEAREST)
        elif settings.style == "blur":
            crop = out.crop((left, top, right, bottom))
            radius = max(4.0, min(region_size) * settings.blur_radius_fraction)
            patch = crop.filter(ImageFilter.GaussianBlur(radius))
        else:
            raise ValueError(f"unknown redaction style {settings.style!r}")

        out.paste(patch, (left, top))
        mask[top:bottom, left:right] = True

    return out, mask, expanded


def pixels_changed_outside(before: Image.Image, after: Image.Image,
                           mask: np.ndarray) -> int:
    """Count pixels that differ outside the painted mask, on decoded arrays.

    Called before any lossy encoding. The expected value is always exactly 0;
    any other value is a defect in the redaction code, not a tolerance to tune.
    """
    a = np.asarray(before)
    b = np.asarray(after)
    if a.shape != b.shape:
        raise ValueError(f"shape changed during redaction: {a.shape} -> {b.shape}")
    differing = np.any(a != b, axis=2) if a.ndim == 3 else (a != b)
    return int(np.count_nonzero(differing & ~mask))


def recompression_delta(image: Image.Image, fmt: str = "WEBP", quality: int = 82) -> dict:
    """How much a lossy save changes pixels everywhere.

    Reported separately so that encoder noise is never confused with a
    redaction defect. This is why preservation is measured before encoding.
    """
    import io

    buffer = io.BytesIO()
    image.save(buffer, format=fmt, quality=quality)
    buffer.seek(0)
    with Image.open(buffer) as reloaded:
        reloaded.load()
        decoded = reloaded.convert(image.mode)
    a, b = np.asarray(image).astype(np.int16), np.asarray(decoded).astype(np.int16)
    delta = np.abs(a - b)
    changed = np.any(delta > 0, axis=2) if a.ndim == 3 else (delta > 0)
    return {
        "format": fmt, "quality": quality,
        "pixels_changed": int(np.count_nonzero(changed)),
        "pixels_total": int(changed.size),
        "fraction_changed": float(np.count_nonzero(changed)) / float(changed.size),
        "max_abs_delta": int(delta.max()),
    }
