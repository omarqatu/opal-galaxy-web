"""The run loop: prepare, detect, merge, redact, verify, score.

One image at a time, one strategy at a time, one model at a time, so that every
cell of the comparison matrix is measured under identical conditions.

The ordering below is not arbitrary:

1. The image is oriented and stripped of metadata *before* anything reads it.
2. Detections are mapped back to full-resolution coordinates before redaction,
   so redaction always happens at native resolution however the analysis was done.
3. Pixel preservation is measured on decoded arrays, before any lossy save.
4. The verification pass runs on the redacted image, and its result is scored
   against the objects the first pass missed -- never as a second vote on the
   objects it already found.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from . import strategies as strategy_module
from .budget import cost
from .dataset import EvaluationImage
from .metrics import COVERAGE_PASS, MATCH_IOU, ImageOutcome, ObjectOutcome, coverage_by_mask, iou
from .providers.base import NON_REDACTED_KINDS, Detection
from .redact import RedactionSettings, apply, load_oriented, pixels_changed_outside


@dataclass
class RunSettings:
    strategy: str = "edge1536"
    redaction: RedactionSettings = None
    two_pass: bool = True
    #: An image is sent to a human whenever the pipeline cannot vouch for it.
    #: These are the production rules from the Phase 0 design, measured here so
    #: that the flag rate is a reported number rather than a hope.
    manual_review_on_uncertain: bool = True
    manual_review_small_face_fraction: float = 0.025
    manual_review_max_detections: int = 25
    manual_review_min_pixels: int = 307_200

    def __post_init__(self):
        if self.redaction is None:
            self.redaction = RedactionSettings()


def _merge(detections: list[Detection], iou_threshold: float = 0.55) -> list[Detection]:
    """Join duplicates produced by overlapping tiles, keeping the larger box.

    Union rather than suppression: for redaction, two partial boxes of one face
    should become one box that covers both, not the more confident of the two.
    """
    merged: list[Detection] = []
    for detection in sorted(detections, key=lambda d: -(d.box[2] - d.box[0]) * (d.box[3] - d.box[1])):
        for index, kept in enumerate(merged):
            if kept.kind == detection.kind and iou(kept.box, detection.box) >= iou_threshold:
                merged[index] = Detection(
                    kept.kind,
                    (min(kept.box[0], detection.box[0]), min(kept.box[1], detection.box[1]),
                     max(kept.box[2], detection.box[2]), max(kept.box[3], detection.box[3])),
                    max(kept.confidence, detection.confidence), kept.note)
                break
        else:
            merged.append(detection)
    return merged


def _truth_in_tile(image: EvaluationImage, tile) -> list[dict]:
    """Ground truth expressed in one tile's coordinates, for offline providers."""
    entries = []
    for obj in image.objects:
        x1 = (obj.box[0] - tile.offset_x) / tile.scale_x
        y1 = (obj.box[1] - tile.offset_y) / tile.scale_y
        x2 = (obj.box[2] - tile.offset_x) / tile.scale_x
        y2 = (obj.box[3] - tile.offset_y) / tile.scale_y
        width, height = tile.image.size
        if x2 <= 0 or y2 <= 0 or x1 >= width or y1 >= height:
            continue
        entries.append({"kind": obj.kind, "size": obj.size,
                        "box": (max(0.0, x1), max(0.0, y1),
                                min(float(width), x2), min(float(height), y2))})
    return entries


def run_image(image: EvaluationImage, provider, settings: RunSettings,
              *, pass2_provider=None, model_name: str = "") -> ImageOutcome:
    started = time.perf_counter()
    outcome = ImageOutcome(image_id=image.image_id, strategy=settings.strategy,
                           model=model_name or getattr(provider, "name", "?"))
    original = load_oriented(image.path)
    tiles = strategy_module.prepare(original, settings.strategy)

    detections: list[Detection] = []
    people_present = False
    uncertain = False
    for tile in tiles:
        if hasattr(provider, "truth_for_tile"):          # offline provider
            provider.truth_for_tile = _truth_in_tile(image, tile)
        result = provider.detect(tile.image, pass_name="analysis")
        if result.error:
            outcome.error = result.error
            outcome.seconds = time.perf_counter() - started
            outcome.flagged_manual = True                 # a failed call is never "clear"
            return outcome
        outcome.tokens_in += result.tokens_in
        outcome.tokens_out += result.tokens_out
        people_present = people_present or result.people_present
        uncertain = uncertain or result.uncertain
        for detection in result.detections:
            detections.append(Detection(detection.kind, tile.to_original(detection.box),
                                        detection.confidence, detection.note))

    detections = _merge(detections)
    redactable = [d for d in detections if d.kind not in NON_REDACTED_KINDS]
    redacted_image, mask, _ = apply(original, [d.box for d in redactable], settings.redaction)
    outcome.pixels_changed_outside = pixels_changed_outside(original, redacted_image, mask)

    # Production routing rules, measured rather than assumed.
    smallest_face_fraction = min(
        [(o.box[3] - o.box[1]) / image.height for o in image.objects if o.kind == "face"],
        default=1.0)
    outcome.flagged_manual = bool(
        (settings.manual_review_on_uncertain and uncertain)
        or len(redactable) > settings.manual_review_max_detections
        or (image.width * image.height) < settings.manual_review_min_pixels
        or smallest_face_fraction < settings.manual_review_small_face_fraction)

    for obj in image.objects:
        if obj.kind in NON_REDACTED_KINDS:
            continue
        best = max((iou(obj.box, d.box) for d in redactable if d.kind == obj.kind), default=0.0)
        covered = coverage_by_mask(obj.box, mask)
        outcome.objects.append(ObjectOutcome(
            image_id=image.image_id, kind=obj.kind, size=obj.size,
            coverage=covered, best_iou=best,
            detected=best >= MATCH_IOU, redacted=covered >= COVERAGE_PASS,
            flagged_manual=outcome.flagged_manual))

    if settings.two_pass and pass2_provider is not None:
        _verify(image, redacted_image, outcome, pass2_provider, settings)

    outcome.seconds = time.perf_counter() - started
    try:
        outcome.cost_usd = cost(outcome.model, outcome.tokens_in, outcome.tokens_out)
    except KeyError:
        outcome.cost_usd = 0.0
    return outcome


def _verify(image: EvaluationImage, redacted_image, outcome: ImageOutcome,
            pass2_provider, settings: RunSettings) -> None:
    """Second pass on the redacted image, scored only against what pass 1 missed."""
    tiles = strategy_module.prepare(redacted_image, settings.strategy)
    found: list[Detection] = []
    for tile in tiles:
        if hasattr(pass2_provider, "inner"):
            truth = _truth_in_tile(image, tile)
            by_box = {o.kind: o for o in outcome.objects}
            for entry in truth:
                matching = by_box.get(entry["kind"])
                entry["already_redacted"] = bool(matching and matching.redacted)
                entry["missed_by_pass1"] = bool(matching and not matching.detected)
            pass2_provider.inner.truth_for_tile = truth
            pass2_provider.truth_for_tile = truth
        result = pass2_provider.detect(tile.image, pass_name="verify")
        if result.error:
            outcome.flagged_manual = True
            return
        outcome.tokens_in += result.tokens_in
        outcome.tokens_out += result.tokens_out
        for detection in result.detections:
            found.append(Detection(detection.kind, tile.to_original(detection.box),
                                   detection.confidence, detection.note))

    for obj_outcome, truth in zip(outcome.objects,
                                  [o for o in image.objects if o.kind not in NON_REDACTED_KINDS]):
        if obj_outcome.detected:
            continue                                   # pass 1 already had it
        recovered = any(d.kind == truth.kind and iou(truth.box, d.box) >= MATCH_IOU
                        for d in found)
        obj_outcome.recovered_by_pass2 = recovered
        if recovered:
            outcome.flagged_manual = True              # a second-pass hit always needs a human


def run_matrix(images: list[EvaluationImage], provider_factory, *, strategies: list[str],
               settings: RunSettings | None = None, pass2_factory=None,
               model_name: str = "") -> dict[str, list[ImageOutcome]]:
    """One list of outcomes per strategy, over the same images and provider."""
    results: dict[str, list[ImageOutcome]] = {}
    for strategy in strategies:
        run_settings = settings or RunSettings()
        run_settings = RunSettings(
            strategy=strategy, redaction=run_settings.redaction,
            two_pass=run_settings.two_pass,
            manual_review_on_uncertain=run_settings.manual_review_on_uncertain,
            manual_review_small_face_fraction=run_settings.manual_review_small_face_fraction,
            manual_review_max_detections=run_settings.manual_review_max_detections,
            manual_review_min_pixels=run_settings.manual_review_min_pixels)
        provider = provider_factory()
        pass2 = pass2_factory(provider) if pass2_factory else None
        results[strategy] = [
            run_image(image, provider, run_settings, pass2_provider=pass2,
                      model_name=model_name or getattr(provider, "name", "?"))
            for image in images]
    return results
