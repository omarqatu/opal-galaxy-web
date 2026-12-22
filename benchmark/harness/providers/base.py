"""Provider interface.

Deliberately narrow: a provider is handed one prepared tile and returns
detections in that tile's pixel coordinates. Everything else -- mapping back to
the original, merging tiles, redaction, scoring -- belongs to the harness, so
that every provider is measured by exactly the same yardstick.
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


@dataclass
class Detection:
    kind: str
    box: tuple[float, float, float, float]   # x1, y1, x2, y2 in tile pixels
    confidence: float = 1.0
    note: str = ""


@dataclass
class ProviderResult:
    detections: list[Detection] = field(default_factory=list)
    people_present: bool = False
    uncertain: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0.0
    raw: dict | None = None
    error: str = ""


class Provider(Protocol):
    name: str
    bills: bool

    def detect(self, tile: Image.Image, *, pass_name: str) -> ProviderResult:
        """Return detections in ``tile``'s own pixel coordinates."""
        ...
