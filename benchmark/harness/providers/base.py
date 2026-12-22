"""Provider interface.

Deliberately narrow: a provider is handed one prepared tile and returns
detections in that tile's pixel coordinates. Everything else -- mapping back to
the original, merging tiles, redaction, scoring -- belongs to the harness, so
that every provider is measured by exactly the same yardstick.

A provider never receives ground truth through this interface. Simulated
providers obtain it by a separate, explicit binding (``bind_truth``) that only
the evaluation layer calls; the production-like pipeline has no access to it and
cannot pass it on. That separation is the whole point: without it, a benchmark
can route an image to manual review using the correct answer and report a clean
run that production would never have achieved.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image

#: The kinds the production design would redact. ``person`` is detected and
#: reported but never redacted: the brief separates "people are present" from
#: "an identifiable face is present", and a worker's back is not a privacy
#: failure.
SENSITIVE_KINDS = (
    "face", "licence_plate", "id_badge", "phone_number", "document",
    "customer_name", "location_identifier", "qr_or_barcode", "screen", "other_pii",
)
NON_REDACTED_KINDS = ("person",)


@dataclass(frozen=True)
class TileGeometry:
    """Where a tile sits in the original image.

    Runtime information, not ground truth: it describes how the harness cut the
    picture up, which a real provider pipeline knows too. Passed to providers so
    that a simulated one can place its own simulated answers correctly.
    """
    offset_x: float
    offset_y: float
    scale_x: float
    scale_y: float
    width: int
    height: int
    index: int = 0


@dataclass
class Detection:
    kind: str
    box: tuple[float, float, float, float]   # x1, y1, x2, y2 in tile pixels
    confidence: float = 1.0
    note: str = ""


@dataclass
class ProviderResult:
    detections: list[Detection] = field(default_factory=list)
    #: None means the provider did not say. Unknown is not false: the pipeline
    #: routes an image to a human rather than assume the reassuring answer.
    people_present: bool | None = None
    uncertain: bool | None = None
    tokens_in: int | None = 0
    tokens_out: int | None = 0
    thinking_tokens: int = 0
    seconds: float = 0.0
    raw: dict | None = None
    error: str = ""
    #: Entries the provider received but could not use: a box with the wrong
    #: number of values, coordinates out of range, an unknown kind. Counted
    #: rather than dropped quietly, because a malformed *sensitive* detection
    #: means something was seen and not located, which must reach a human.
    malformed: int = 0
    #: True when the response itself could not be parsed or failed validation.
    malformed_response: bool = False
    #: Why it failed, for the report and for the manual-review reason.
    malformed_reason: str = ""


def validate_detection(kind: str, box, confidence, width: int, height: int,
                       *, tolerance: float = 1.0) -> Detection | None:
    """Return a usable Detection, or None if the entry is malformed.

    Rejects: a box without four finite numbers, an inverted or zero-area box,
    and a box that lies substantially outside the tile. A box that merely
    overshoots the edge slightly is clipped rather than rejected, because models
    routinely return coordinates a pixel or two past the boundary and discarding
    those would throw away real detections.
    """
    if kind not in SENSITIVE_KINDS and kind not in NON_REDACTED_KINDS:
        return None
    try:
        values = [float(v) for v in box]
    except (TypeError, ValueError):
        return None
    if len(values) != 4 or not all(v == v and abs(v) != float("inf") for v in values):
        return None

    x1, x2 = sorted((values[0], values[2]))
    y1, y2 = sorted((values[1], values[3]))
    if x2 - x1 <= 0 or y2 - y1 <= 0:
        return None
    # Entirely outside, or starting far outside: not a clipping case.
    if x1 < -tolerance * width or y1 < -tolerance * height:
        return None
    if x1 >= width or y1 >= height or x2 <= 0 or y2 <= 0:
        return None

    clipped = (max(0.0, x1), max(0.0, y1), min(float(width), x2), min(float(height), y2))
    if clipped[2] - clipped[0] <= 0 or clipped[3] - clipped[1] <= 0:
        return None
    try:
        score = float(confidence)
    except (TypeError, ValueError):
        score = 0.0
    return Detection(kind=kind, box=clipped, confidence=max(0.0, min(1.0, score)))


class Provider(Protocol):
    name: str
    bills: bool

    def detect(self, tile: Image.Image, *, pass_name: str,
               geometry: TileGeometry | None = None) -> ProviderResult:
        """Return detections in ``tile``'s own pixel coordinates."""
        ...
