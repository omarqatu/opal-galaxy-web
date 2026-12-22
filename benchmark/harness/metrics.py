"""Scoring.

The privacy question is not "did the model draw a box near the face?" but
"is the face gone from the published pixels?". So the primary measure is
**coverage**: the fraction of a ground-truth object's area that ends up inside
the redaction mask actually applied to the image. Detection IoU is reported
alongside it, because it explains *why* coverage failed, but it never decides
whether an image passed.

Nothing here rounds a failure away. Raw counts are carried through to the
report next to every rate, and every rate is given with a Wilson score
interval so that "0 failures out of 40" is not read as "0% failure rate".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

Box = tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels

#: Object height as a fraction of image height. Chosen so that "small" covers
#: the range the Phase 0 report flagged as the riskiest (a face under ~2.5% of
#: frame height), with a margin.
SIZE_BANDS = (("small", 0.0, 0.03), ("medium", 0.03, 0.08), ("large", 0.08, 1.01))

#: A ground-truth object counts as redacted only at near-total coverage.
#: Anything less leaves identifiable pixels on the page.
COVERAGE_PASS = 0.98
#: IoU at which a prediction is considered to be "about" a ground-truth object,
#: for diagnosis only.
MATCH_IOU = 0.30


def size_class(box: Box, image_height: int) -> str:
    height_fraction = (box[3] - box[1]) / float(image_height)
    for name, low, high in SIZE_BANDS:
        if low <= height_fraction < high:
            return name
    return "large"


def area(box: Box) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def intersection(a: Box, b: Box) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def iou(a: Box, b: Box) -> float:
    inter = intersection(a, b)
    union = area(a) + area(b) - inter
    return inter / union if union > 0 else 0.0


def coverage_by_mask(box: Box, mask) -> float:
    """Fraction of ``box`` covered by a boolean numpy mask of applied redaction.

    Measured on the mask that was really painted, including the safety margin
    and any clipping at the image edge -- not on the model's raw boxes.
    """
    import numpy as np

    x1, y1 = int(math.floor(box[0])), int(math.floor(box[1]))
    x2, y2 = int(math.ceil(box[2])), int(math.ceil(box[3]))
    x1, y1 = max(0, x1), max(0, y1)
    y2, x2 = min(mask.shape[0], y2), min(mask.shape[1], x2)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    window = mask[y1:y2, x1:x2]
    return float(np.count_nonzero(window)) / float(window.size)


def wilson(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval. Correct at 0 and at n, where the normal interval is not."""
    if total == 0:
        return (0.0, 1.0)
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = (z / denominator) * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return (max(0.0, centre - margin), min(1.0, centre + margin))


@dataclass
class ObjectOutcome:
    image_id: str
    kind: str
    size: str
    coverage: float
    best_iou: float
    detected: bool          # a prediction of the same kind matched at MATCH_IOU
    redacted: bool          # coverage >= COVERAGE_PASS
    recovered_by_pass2: bool = False
    flagged_manual: bool = False  # the image was routed to manual review anyway


@dataclass
class ImageOutcome:
    image_id: str
    objects: list[ObjectOutcome] = field(default_factory=list)
    pixels_changed_outside: int = 0
    flagged_manual: bool = False
    strategy: str = ""
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    error: str = ""
    #: Why the pipeline refused to clear this image, in its own words. Recorded
    #: so the report can show *which* runtime signal did the saving, rather
    #: than only that something did.
    review_reasons: list[str] = field(default_factory=list)
    detections: int = 0
    false_positives: int = 0

    @property
    def leaked_objects(self) -> list[ObjectOutcome]:
        """Objects still visible AND not saved by a manual-review flag.

        An image that the pipeline refused to clear is not a privacy failure:
        a human must open it. Only an object that would reach the page counts.
        """
        return [o for o in self.objects if not o.redacted and not self.flagged_manual]

    @property
    def is_privacy_failure(self) -> bool:
        return bool(self.leaked_objects)


def _reason_counts(outcomes: list[ImageOutcome]) -> dict[str, int]:
    """How often each routing rule fired.

    Reported because a 20% manual-review rate driven by one over-eager rule is
    a different problem from the same rate spread across all of them.
    """
    counts: dict[str, int] = {}
    for image in outcomes:
        for reason in image.review_reasons:
            key = reason.split(";")[0]
            for marker in (" is ", " of ", " (", ": "):
                if marker in key:
                    key = key.split(marker)[0]
                    break
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def summarise(outcomes: list[ImageOutcome]) -> dict:
    """Per-object and per-image false negatives, split by kind and size band."""
    per_object: dict[tuple[str, str], dict[str, int]] = {}
    for image in outcomes:
        for obj in image.objects:
            bucket = per_object.setdefault((obj.kind, obj.size), {"total": 0, "redacted": 0,
                                                                  "detected": 0, "leaked": 0,
                                                                  "saved_by_flag": 0,
                                                                  "recovered_pass2": 0})
            bucket["total"] += 1
            bucket["detected"] += int(obj.detected)
            bucket["redacted"] += int(obj.redacted)
            bucket["recovered_pass2"] += int(obj.recovered_by_pass2)
            if not obj.redacted:
                if image.flagged_manual:
                    bucket["saved_by_flag"] += 1
                else:
                    bucket["leaked"] += 1

    object_rows = []
    for (kind, size), bucket in sorted(per_object.items()):
        low, high = wilson(bucket["leaked"], bucket["total"])
        object_rows.append({
            "kind": kind, "size": size, **bucket,
            "leak_rate": bucket["leaked"] / bucket["total"] if bucket["total"] else 0.0,
            "leak_ci95": [low, high],
        })

    images_with_objects = [i for i in outcomes if i.objects]
    failed_images = [i for i in images_with_objects if i.is_privacy_failure]
    clean_images = [i for i in outcomes if not i.objects]
    touched_clean = [i for i in clean_images if i.pixels_changed_outside > 0]
    low, high = wilson(len(failed_images), len(images_with_objects))

    return {
        "per_object": object_rows,
        "per_image": {
            "images_with_sensitive_objects": len(images_with_objects),
            "images_with_a_leak": len(failed_images),
            "leak_rate": (len(failed_images) / len(images_with_objects)) if images_with_objects else 0.0,
            "leak_ci95": [low, high],
            "failed_image_ids": [i.image_id for i in failed_images],
        },
        "pixel_preservation": {
            "images_checked": len(outcomes),
            "images_with_changes_outside_redaction": sum(
                1 for i in outcomes if i.pixels_changed_outside > 0),
            "total_pixels_changed_outside": sum(i.pixels_changed_outside for i in outcomes),
            "clean_images_total": len(clean_images),
            "clean_images_touched": len(touched_clean),
            "clean_images_touched_ids": [i.image_id for i in touched_clean],
        },
        "manual_review": {
            "images_flagged": sum(1 for i in outcomes if i.flagged_manual),
            "flag_rate": (sum(1 for i in outcomes if i.flagged_manual) / len(outcomes))
                         if outcomes else 0.0,
            "reasons": _reason_counts(outcomes),
        },
        "false_positives": {
            "detections": sum(i.detections for i in outcomes),
            "false_positives": sum(i.false_positives for i in outcomes),
            "rate": (sum(i.false_positives for i in outcomes)
                     / sum(i.detections for i in outcomes))
                    if sum(i.detections for i in outcomes) else 0.0,
        },
        "cost": {
            "images": len(outcomes),
            "tokens_in": sum(i.tokens_in for i in outcomes),
            "tokens_out": sum(i.tokens_out for i in outcomes),
            "usd": round(sum(i.cost_usd for i in outcomes), 6),
            "seconds_total": round(sum(i.seconds for i in outcomes), 2),
            "seconds_per_image": round(
                sum(i.seconds for i in outcomes) / len(outcomes), 2) if outcomes else 0.0,
        },
        "errors": [{"image_id": i.image_id, "error": i.error} for i in outcomes if i.error],
    }


def pass2_independence(outcomes: list[ImageOutcome]) -> dict:
    """Does the verification pass catch what the first pass missed?

    The question the decision brief asks. Two successes from one model on one
    image are not independent evidence, so what is reported is the *conditional*
    recovery rate: of the objects the first pass left visible, how many did the
    second pass find? A low number means the second pass is confirming the first
    pass's blind spots rather than covering them.
    """
    missed = [o for i in outcomes for o in i.objects if not o.detected]
    recovered = [o for o in missed if o.recovered_by_pass2]
    low, high = wilson(len(recovered), len(missed))
    by_size: dict[str, dict[str, int]] = {}
    for obj in missed:
        bucket = by_size.setdefault(obj.size, {"missed": 0, "recovered": 0})
        bucket["missed"] += 1
        bucket["recovered"] += int(obj.recovered_by_pass2)
    return {
        "objects_missed_by_pass1": len(missed),
        "recovered_by_pass2": len(recovered),
        "conditional_recovery_rate": (len(recovered) / len(missed)) if missed else None,
        "recovery_ci95": [low, high],
        "by_size": by_size,
        "interpretation": (
            "A recovery rate near zero means the second pass shares the first pass's "
            "blind spots and must not be counted as an independent safeguard."
        ),
    }
