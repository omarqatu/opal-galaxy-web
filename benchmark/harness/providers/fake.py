"""Offline providers. They never touch the network and never bill.

``ScriptedProvider`` replays recorded or simulated responses so the whole
pipeline -- strategies, coordinate mapping, redaction, scoring, reporting --
can be exercised and tested without a paid call. Its failure model is
deliberate: it is configured to miss small objects at a chosen rate, so that
the harness is proven to *report* leaks rather than only to report successes.

``Pass2Provider`` wraps a provider and answers a second-pass question on the
already-redacted image. Its correlation with the first pass is configurable,
which is how the "are two passes independent?" measurement is itself tested.
"""
from __future__ import annotations

import random
import time

from PIL import Image

from .base import Detection, ProviderResult


class ScriptedProvider:
    """Simulates a detector with a size-dependent miss rate.

    ``truth_lookup`` maps a tile identity to the ground-truth objects that fall
    inside it, in tile coordinates. The provider then decides, per object,
    whether to "see" it.
    """

    bills = False

    def __init__(self, name: str = "fake", *, miss_rates: dict[str, float] | None = None,
                 jitter_px: float = 3.0, false_positive_rate: float = 0.0,
                 seed: int = 20261222):
        self.name = name
        self.miss_rates = miss_rates or {"small": 0.35, "medium": 0.08, "large": 0.01}
        self.jitter_px = jitter_px
        self.false_positive_rate = false_positive_rate
        self.random = random.Random(seed)
        self.truth_for_tile = None   # set by the runner before each tile

    def detect(self, tile: Image.Image, *, pass_name: str) -> ProviderResult:
        started = time.perf_counter()
        detections: list[Detection] = []
        people = False
        truth = list(self.truth_for_tile or [])
        width, height = tile.size

        for obj in truth:
            kind, box, size = obj["kind"], obj["box"], obj["size"]
            if kind == "person":
                people = True
                continue
            if self.random.random() < self.miss_rates.get(size, 0.05):
                continue
            jitter = self.jitter_px
            detections.append(Detection(
                kind=kind,
                box=(max(0.0, box[0] + self.random.uniform(-jitter, jitter)),
                     max(0.0, box[1] + self.random.uniform(-jitter, jitter)),
                     min(float(width), box[2] + self.random.uniform(-jitter, jitter)),
                     min(float(height), box[3] + self.random.uniform(-jitter, jitter))),
                confidence=round(self.random.uniform(0.70, 0.97), 2)))

        if self.random.random() < self.false_positive_rate:
            x = self.random.uniform(0, width * 0.7)
            y = self.random.uniform(0, height * 0.7)
            detections.append(Detection("face", (x, y, x + width * 0.05, y + height * 0.05),
                                        confidence=0.41, note="simulated false positive"))

        tokens_in = (width * height) // 2000 + 900
        return ProviderResult(
            detections=detections, people_present=people,
            uncertain=any(d.confidence < 0.5 for d in detections),
            tokens_in=tokens_in, tokens_out=120 + 40 * len(detections),
            seconds=time.perf_counter() - started)


class Pass2Provider:
    """A verification pass whose independence from pass 1 is controllable.

    ``correlation`` 1.0 means the second pass misses exactly what the first
    missed (no safety added at all); 0.0 means it is fully independent. Real
    behaviour sits somewhere between, and measuring where is the point of the
    benchmark -- this class exists so that the measurement itself has a
    known-answer test.
    """

    bills = False

    def __init__(self, inner: ScriptedProvider, *, correlation: float = 0.85,
                 seed: int = 7):
        self.inner = inner
        self.name = f"{inner.name}-pass2"
        self.correlation = correlation
        self.random = random.Random(seed)

    def detect(self, tile: Image.Image, *, pass_name: str = "verify") -> ProviderResult:
        truth = list(self.inner.truth_for_tile or [])
        started = time.perf_counter()
        detections = []
        for obj in truth:
            if obj.get("already_redacted"):
                continue          # genuinely gone from the pixels; nothing to find
            if obj["kind"] == "person":
                continue
            missed_before = obj.get("missed_by_pass1", False)
            miss_now = (self.random.random() < self.correlation) if missed_before \
                else (self.random.random() < 0.05)
            if miss_now:
                continue
            detections.append(Detection(obj["kind"], tuple(obj["box"]), confidence=0.8))
        width, height = tile.size
        return ProviderResult(detections=detections, tokens_in=(width * height) // 2000 + 300,
                              tokens_out=90, seconds=time.perf_counter() - started)
