"""Offline providers. They never touch the network and never bill.

These are the only components in the harness that are allowed to see ground
truth, and they see it through one explicit door: ``bind_truth``, called by the
evaluation layer. The truth is used strictly to *simulate what a detector would
have returned*; it never leaves these classes, and the pipeline that makes
routing decisions has no path to it.

``ScriptedProvider`` misses objects at a configurable, size-dependent rate, so
the harness can be proven to report leaks rather than only successes.

``Pass2Provider`` answers a second-pass question on the already-redacted image.
It decides whether a region is still visible by *looking at the pixels it was
given* -- the same evidence a real verification model has -- rather than by
consulting a mask. Its correlation with the first pass is configurable, which is
how the independence measurement gets a known-answer test.
"""
from __future__ import annotations

import random
import time

import numpy as np
from PIL import Image

from ..budget import register_offline_model
from .base import Detection, ProviderResult, TileGeometry


def truth_in_tile(objects, geometry: TileGeometry) -> list[dict]:
    """Map ground-truth objects into one tile's coordinates. Simulation only."""
    entries = []
    for obj in objects:
        x1 = (obj["box"][0] - geometry.offset_x) / geometry.scale_x
        y1 = (obj["box"][1] - geometry.offset_y) / geometry.scale_y
        x2 = (obj["box"][2] - geometry.offset_x) / geometry.scale_x
        y2 = (obj["box"][3] - geometry.offset_y) / geometry.scale_y
        if x2 <= 0 or y2 <= 0 or x1 >= geometry.width or y1 >= geometry.height:
            continue
        entries.append({
            "id": obj["id"], "kind": obj["kind"], "size": obj["size"],
            "box": (max(0.0, x1), max(0.0, y1),
                    min(float(geometry.width), x2), min(float(geometry.height), y2))})
    return entries


class SimulatedProvider:
    """Base for offline providers: holds the truth binding and nothing else."""

    bills = False

    def __init__(self):
        self._objects: list[dict] = []
        self.missed_ids: set[str] = set()
        self.seen_ids: set[str] = set()

    def bind_truth(self, objects: list[dict]) -> None:
        """Called by the evaluation layer before an image is analysed.

        ``objects`` are dicts with ``id``, ``kind``, ``size`` and ``box`` in
        full-resolution original coordinates.
        """
        self._objects = list(objects)
        self.missed_ids = set()
        self.seen_ids = set()


class ScriptedProvider(SimulatedProvider):
    """Simulates a detector with a size-dependent miss rate."""

    def __init__(self, name: str = "fake", *, miss_rates: dict[str, float] | None = None,
                 jitter_px: float = 3.0, false_positive_rate: float = 0.0,
                 uncertain_rate: float = 0.0, seed: int = 20261222):
        super().__init__()
        self.name = name
        register_offline_model(name)
        self.miss_rates = miss_rates or {"small": 0.35, "medium": 0.08, "large": 0.01}
        self.jitter_px = jitter_px
        self.false_positive_rate = false_positive_rate
        self.uncertain_rate = uncertain_rate
        self.random = random.Random(seed)

    def detect(self, tile: Image.Image, *, pass_name: str = "analysis",
               geometry: TileGeometry | None = None) -> ProviderResult:
        started = time.perf_counter()
        width, height = tile.size
        geometry = geometry or TileGeometry(0.0, 0.0, 1.0, 1.0, width, height)
        detections: list[Detection] = []
        people = False

        for obj in truth_in_tile(self._objects, geometry):
            if obj["kind"] == "person":
                people = True
                continue
            if self.random.random() < self.miss_rates.get(obj["size"], 0.05):
                self.missed_ids.add(obj["id"])
                continue
            self.seen_ids.add(obj["id"])
            jitter = self.jitter_px
            box = obj["box"]
            detections.append(Detection(
                kind=obj["kind"],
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

        return ProviderResult(
            detections=detections, people_present=people,
            uncertain=self.random.random() < self.uncertain_rate,
            tokens_in=(width * height) // 2000 + 900,
            tokens_out=120 + 40 * len(detections),
            seconds=time.perf_counter() - started)


class FixedProvider:
    """Returns the same answer whatever it is shown. No truth binding at all.

    Used to prove that routing depends on detector output and pixels, and not
    on annotations: run it against two different sets of ground truth and the
    decision must be identical.
    """

    bills = False

    def __init__(self, detections: list[Detection] | None = None, *, name: str = "fixed",
                 people_present: bool = False, uncertain: bool = False,
                 error: str = "", malformed: int = 0, malformed_response: bool = False):
        self.name = name
        register_offline_model(name)
        self._detections = detections or []
        self._people = people_present
        self._uncertain = uncertain
        self._error = error
        self._malformed = malformed
        self._malformed_response = malformed_response
        self.calls = 0

    def detect(self, tile: Image.Image, *, pass_name: str = "analysis",
               geometry: TileGeometry | None = None) -> ProviderResult:
        self.calls += 1
        return ProviderResult(
            detections=[Detection(d.kind, d.box, d.confidence, d.note)
                        for d in self._detections],
            people_present=self._people, uncertain=self._uncertain, error=self._error,
            malformed=self._malformed, malformed_response=self._malformed_response,
            tokens_in=1000, tokens_out=100)


class Pass2Provider(SimulatedProvider):
    """A verification pass whose independence from pass 1 is controllable.

    ``correlation`` 1.0 means it misses exactly what the first pass missed, so
    it adds no safety at all; 0.0 means it is fully independent.
    """

    def __init__(self, inner: ScriptedProvider, *, correlation: float = 0.85,
                 seed: int = 7, uncertain: bool = False):
        super().__init__()
        self.inner = inner
        self.name = f"{inner.name}-pass2"
        register_offline_model(self.name)
        self.correlation = correlation
        self.uncertain = uncertain
        self.random = random.Random(seed)

    def bind_truth(self, objects: list[dict]) -> None:
        super().bind_truth(objects)

    def detect(self, tile: Image.Image, *, pass_name: str = "verify",
               geometry: TileGeometry | None = None) -> ProviderResult:
        started = time.perf_counter()
        width, height = tile.size
        geometry = geometry or TileGeometry(0.0, 0.0, 1.0, 1.0, width, height)
        detections: list[Detection] = []

        for obj in truth_in_tile(self._objects, geometry):
            if obj["kind"] == "person":
                continue
            if _region_is_painted(tile, obj["box"]):
                continue              # genuinely gone from the pixels it can see
            missed_before = obj["id"] in self.inner.missed_ids
            miss_now = (self.random.random() < self.correlation) if missed_before \
                else (self.random.random() < 0.05)
            if miss_now:
                continue
            detections.append(Detection(obj["kind"], obj["box"], confidence=0.8))

        return ProviderResult(detections=detections, uncertain=self.uncertain,
                              people_present=False,
                              tokens_in=(width * height) // 2000 + 300, tokens_out=90,
                              seconds=time.perf_counter() - started)


def _region_is_painted(tile: Image.Image, box, *, flat_tolerance: int = 2) -> bool:
    """Has this region been flattened by redaction?

    Decided from the pixels alone -- the same evidence a real verification model
    would have. A solid fill leaves a region with essentially no variation.
    """
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(tile.size[0], x2), min(tile.size[1], y2)
    if x2 - x1 < 2 or y2 - y1 < 2:
        return False
    patch = np.asarray(tile.crop((x1, y1, x2, y2)))
    return bool(patch.max() - patch.min() <= flat_tolerance)
