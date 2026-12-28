"""The production-like pipeline: pixels in, a redacted image and a decision out.

**This module has no access to ground truth and must never be given any.** It
imports nothing from ``dataset`` and takes no annotation argument. Everything it
decides is decided from the image, the detector's own output, and the redaction
it actually performed -- the three things that will exist in production.

That constraint is the whole reason the module exists separately. An earlier
version routed an image to manual review when the *annotated* smallest face was
small, which meant a detector that saw nothing still produced a clean run: the
benchmark was quietly using the answer key to rescue the model. Any measurement
taken that way overstates safety, and overstating safety is the one error this
project cannot afford.

The routing rules below are therefore all runtime signals. Several are
deliberately pessimistic: when the pipeline cannot vouch for an image, it says
so and a human looks. An image sent for review unnecessarily costs a minute. An
image cleared wrongly publishes somebody's face.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from . import strategies as strategy_module
from .ledger import BudgetLedger, NullLedger
from .metrics import coverage_by_mask, iou
from .providers.base import NON_REDACTED_KINDS, Detection, ProviderResult
from .redact import RedactionSettings, apply


@dataclass
class PipelineSettings:
    strategy: str = "edge1536"
    redaction: RedactionSettings = None
    two_pass: bool = True

    # ---- manual-review routing, from runtime signals only -------------------
    #: The detector said it was unsure. Always a review.
    flag_on_uncertain: bool = True
    #: A call failed. An image we could not analyse is never "clear".
    flag_on_error: bool = True
    #: A *detected* face this small means the picture contains faces near the
    #: limit of what the detector resolves, so others may have been missed.
    #: Measured against detections, never against annotations.
    small_face_fraction: float = 0.025
    #: A crowd is beyond what single-shot detection should be trusted with.
    max_detections: int = 25
    #: Too few pixels to judge.
    min_pixels: int = 307_200
    #: Any detection below this confidence sends the image to a human.
    min_confidence: float = 0.35
    #: A person is visible but no face was found. Either they are turned away --
    #: or a face was missed. The pipeline cannot tell which, so a human does.
    flag_person_without_face: bool = True
    #: Every sensitive detection must end up essentially fully covered by the
    #: mask that was actually painted. Anything less is a redaction defect.
    min_coverage: float = 0.98
    #: A malformed sensitive detection means the model saw something and failed
    #: to locate it. Never ignored.
    flag_on_malformed: bool = True
    #: A provider that did not state people_present / uncertain has told us
    #: nothing about them. Unknown is not false.
    flag_on_unknown_safety_fields: bool = True
    #: Pass 2 finding anything on the redacted image is a residual.
    flag_on_pass2_detection: bool = True

    def __post_init__(self):
        if self.redaction is None:
            self.redaction = RedactionSettings()


@dataclass
class PipelineResult:
    detections: list[Detection] = field(default_factory=list)
    redacted: Image.Image | None = None
    safety_fields_unknown: bool = False
    mask: np.ndarray | None = None
    pixels_changed_outside: int = 0
    needs_manual_review: bool = False
    review_reasons: list[str] = field(default_factory=list)
    people_present: bool = False
    uncertain: bool = False
    malformed: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    error: str = ""
    #: Second-pass outcome, for the independence measurement. Reporting only --
    #: the safety decision is already recorded in review_reasons.
    pass2_detections: list[Detection] = field(default_factory=list)
    pass2_ran: bool = False
    pass2_error: str = ""

    def flag(self, reason: str) -> None:
        if reason not in self.review_reasons:
            self.review_reasons.append(reason)
        self.needs_manual_review = True


def _merge(detections: list[Detection], iou_threshold: float = 0.55) -> list[Detection]:
    """Join duplicates produced by overlapping tiles, keeping the union.

    Union rather than suppression: for redaction, two partial boxes of one face
    should become one box covering both, not whichever was more confident.

    Boxes are compared only within the same kind, and every box is kept unless
    it genuinely overlaps another, so several faces in one picture stay several
    detections. Collapsing by kind would merge a whole crowd into one rectangle.
    """
    merged: list[Detection] = []
    for detection in sorted(detections,
                            key=lambda d: -(d.box[2] - d.box[0]) * (d.box[3] - d.box[1])):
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


def _charge(ledger, result: ProviderResult, model: str, *, pass_name: str,
            fallback_in: int, fallback_out: int, image_ref: str, attempt: int = 1) -> float:
    """Account for one provider call, successful or not."""
    outcome = "error" if result.error else ("malformed" if result.malformed_response else "ok")
    charge = ledger.record(
        model, tokens_in=result.tokens_in, tokens_out=result.tokens_out,
        fallback_tokens_in=fallback_in, fallback_tokens_out=fallback_out,
        thinking_tokens=result.thinking_tokens, pass_name=pass_name,
        attempt=attempt, outcome=outcome, image_ref=image_ref)
    return charge.usd


def analyse(image: Image.Image, provider, settings: PipelineSettings | None = None, *,
            pass2_provider=None, ledger: BudgetLedger | None = None,
            model_name: str = "", image_ref: str = "") -> PipelineResult:
    """Run detection, redaction and verification on one already-oriented image.

    Takes a PIL image, not an evaluation record. There is no parameter through
    which annotations could arrive.
    """
    import time

    started = time.perf_counter()
    settings = settings or PipelineSettings()
    ledger = ledger or NullLedger()
    model = model_name or getattr(provider, "name", "?")
    result = PipelineResult()

    tiles = strategy_module.prepare(image, settings.strategy)
    collected: list[Detection] = []

    for index, tile in enumerate(tiles):
        geometry = tile.geometry(index)
        fallback_in = strategy_module.estimate_image_tokens(*tile.image.size) + 1100
        fallback_out = 600
        ledger.preflight(model, tokens_in=fallback_in, tokens_out=fallback_out,
                         pass_name="analysis")
        call = provider.detect(tile.image, pass_name="analysis", geometry=geometry)
        result.cost_usd += _charge(ledger, call, model, pass_name="analysis",
                                   fallback_in=fallback_in, fallback_out=fallback_out,
                                   image_ref=image_ref)
        result.tokens_in += int(call.tokens_in or 0)
        result.tokens_out += int(call.tokens_out or 0) + int(call.thinking_tokens or 0)

        if call.error:
            result.error = call.error
            if settings.flag_on_error:
                result.flag(f"analysis call failed: {call.error}")
            result.seconds = time.perf_counter() - started
            return result

        if call.people_present is None or call.uncertain is None:
            result.safety_fields_unknown = True
        result.people_present = result.people_present or bool(call.people_present)
        result.uncertain = result.uncertain or bool(call.uncertain)
        result.malformed += call.malformed
        if call.malformed_response:
            result.flag("analysis response failed validation"
                        + (f": {call.malformed_reason}" if call.malformed_reason else ""))

        for detection in call.detections:
            collected.append(Detection(detection.kind, tile.to_original(detection.box),
                                       detection.confidence, detection.note))

    result.detections = _merge(collected)
    redactable = [d for d in result.detections if d.kind not in NON_REDACTED_KINDS]

    redacted, mask, _ = apply(image, [d.box for d in redactable], settings.redaction)
    result.redacted = redacted
    result.mask = mask
    result.pixels_changed_outside = _pixels_outside(image, redacted, mask)

    _apply_routing_rules(result, image, redactable, settings)

    if settings.two_pass and pass2_provider is not None:
        _verify(result, redacted, pass2_provider, settings, ledger,
                model_name=getattr(pass2_provider, "name", model), image_ref=image_ref)

    result.seconds = time.perf_counter() - started
    return result


def _pixels_outside(before, after, mask) -> int:
    from .redact import pixels_changed_outside
    return pixels_changed_outside(before, after, mask)


def _apply_routing_rules(result: PipelineResult, image: Image.Image,
                         redactable: list[Detection], settings: PipelineSettings) -> None:
    width, height = image.size

    if settings.flag_on_uncertain and result.uncertain:
        result.flag("detector reported uncertainty")
    if settings.flag_on_unknown_safety_fields and result.safety_fields_unknown:
        result.flag("detector did not state people_present / uncertain; "
                    "unknown is not false")
    if settings.flag_on_malformed and result.malformed:
        result.flag(f"{result.malformed} malformed detection(s) could not be located")
    if len(redactable) > settings.max_detections:
        result.flag(f"{len(redactable)} sensitive regions, above the limit of "
                    f"{settings.max_detections}")
    if width * height < settings.min_pixels:
        result.flag(f"image is only {width}x{height}, below the minimum for reliable detection")

    faces = [d for d in redactable if d.kind == "face"]
    if faces:
        smallest = min((d.box[3] - d.box[1]) / height for d in faces)
        if smallest < settings.small_face_fraction:
            result.flag(f"smallest detected face is {smallest:.1%} of frame height; "
                        "faces near the resolution limit may have been missed")
    if settings.flag_person_without_face and result.people_present and not faces:
        result.flag("a person is present but no face was detected")

    for detection in redactable:
        if detection.confidence < settings.min_confidence:
            result.flag(f"low-confidence {detection.kind} detection "
                        f"({detection.confidence:.2f})")
            break

    if result.mask is not None:
        for detection in redactable:
            covered = coverage_by_mask(detection.box, result.mask)
            if covered < settings.min_coverage:
                result.flag(f"a detected {detection.kind} is only {covered:.0%} covered by "
                            "the redaction actually applied")
                break

    if result.pixels_changed_outside:
        result.flag(f"{result.pixels_changed_outside} pixels changed outside the "
                    "redacted regions")


def _verify(result: PipelineResult, redacted: Image.Image, pass2_provider,
            settings: PipelineSettings, ledger, *, model_name: str, image_ref: str) -> None:
    """Second pass over the redacted image.

    Every outcome here is treated as a reason for a human to look:

    * a failed call -- we did not verify, so we cannot claim we did;
    * an unparseable or malformed response -- same;
    * ``uncertain`` with no detections -- the model is telling us it could not
      judge the image, which is precisely when an automated clearance is worth
      least. Reading that as "nothing found" was a real defect: a response of
      "I am not sure" became a pass;
    * any sensitive detection at all -- a residual survived redaction.

    The recovery statistics are computed later, by the evaluation layer, from
    ``pass2_detections``. They are reporting only: the safety decision is made
    here, and is never conditioned on how the numbers come out.
    """
    tiles = strategy_module.prepare(redacted, settings.strategy)
    result.pass2_ran = True
    found: list[Detection] = []

    for index, tile in enumerate(tiles):
        geometry = tile.geometry(index)
        fallback_in = strategy_module.estimate_image_tokens(*tile.image.size) + 900
        fallback_out = 150
        ledger.preflight(model_name, tokens_in=fallback_in, tokens_out=fallback_out,
                         pass_name="verify")
        call = pass2_provider.detect(tile.image, pass_name="verify", geometry=geometry)
        result.cost_usd += _charge(ledger, call, model_name, pass_name="verify",
                                   fallback_in=fallback_in, fallback_out=fallback_out,
                                   image_ref=image_ref)
        result.tokens_in += int(call.tokens_in or 0)
        result.tokens_out += int(call.tokens_out or 0) + int(call.thinking_tokens or 0)

        if call.error:
            result.pass2_error = call.error
            result.flag(f"verification call failed: {call.error}")
            return
        if call.malformed_response:
            result.flag("verification response failed validation"
                        + (f": {call.malformed_reason}" if call.malformed_reason else ""))
        if call.malformed:
            result.malformed += call.malformed
            result.flag(f"{call.malformed} malformed detection(s) in verification")
        if call.uncertain:
            result.flag("verification pass reported uncertainty")
        if (settings.flag_on_unknown_safety_fields
                and (call.uncertain is None or call.people_present is None)):
            result.safety_fields_unknown = True
            result.flag("verification pass did not state people_present / uncertain; "
                        "unknown is not false")

        for detection in call.detections:
            if detection.kind in NON_REDACTED_KINDS:
                continue
            found.append(Detection(detection.kind, tile.to_original(detection.box),
                                   detection.confidence, detection.note))

    result.pass2_detections = found
    if found and settings.flag_on_pass2_detection:
        kinds = sorted({d.kind for d in found})
        result.flag(f"verification found {len(found)} residual region(s) "
                    f"({', '.join(kinds)}) after redaction")
