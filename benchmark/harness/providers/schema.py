"""Strict validation of a detector's response.

The rule here is narrow and absolute: **a safety field that is absent is
unknown, never false.**

The defect this module exists to prevent was real and quiet. ``{"detections":
[]}`` was accepted as a clean result, because the parser read the two safety
fields with ``payload.get(name, False)``. A model that answered without saying
whether it was uncertain, or whether a person was present, was therefore
recorded as *certain* that *no person* was there — the most reassuring possible
reading of a response that in fact said neither. An image could be cleared for
publication on the strength of it.

So nothing is defaulted. A required field that is missing, of the wrong type, or
out of range makes the whole response malformed, and a malformed response routes
the image to a human on either pass.

Individual detection entries are treated less harshly, because one bad entry
among twenty good ones should not discard the good ones: a malformed entry is
counted and reported, and the count itself forces manual review, since a
detection that cannot be located is something the model saw and we cannot act
on.
"""
from __future__ import annotations

from dataclasses import dataclass

from .base import NON_REDACTED_KINDS, SENSITIVE_KINDS

ALLOWED_KINDS = frozenset(SENSITIVE_KINDS) | frozenset(NON_REDACTED_KINDS)

#: Fields the response schema requires, with the type each must have.
#: ``bool`` is checked strictly: 1 and 0 are not accepted for a flag, because a
#: model emitting integers where booleans were demanded is not following the
#: schema and its other fields deserve no more trust.
REQUIRED_FIELDS = {"people_present": bool, "uncertain": bool, "detections": list}


@dataclass
class ValidationResult:
    ok: bool
    reason: str = ""
    people_present: bool | None = None
    uncertain: bool | None = None
    entries: list[dict] | None = None
    malformed: int = 0


def validate_response(payload) -> ValidationResult:
    """Check a decoded response against the required shape.

    Returns ``ok=False`` with a reason when the response as a whole cannot be
    trusted. ``people_present`` and ``uncertain`` are returned as ``None`` in
    that case — unknown, not false.
    """
    if not isinstance(payload, dict):
        return ValidationResult(False, f"response is {type(payload).__name__}, not an object")

    missing = [name for name in REQUIRED_FIELDS if name not in payload]
    if missing:
        return ValidationResult(
            False, f"required field(s) absent: {', '.join(sorted(missing))}. "
                   "An absent safety field is unknown, never false.")

    wrong = []
    for name, expected in REQUIRED_FIELDS.items():
        value = payload[name]
        if expected is bool:
            if not isinstance(value, bool):
                wrong.append(f"{name} is {type(value).__name__}, not a boolean")
        elif not isinstance(value, expected):
            wrong.append(f"{name} is {type(value).__name__}, not {expected.__name__}")
    if wrong:
        return ValidationResult(False, "; ".join(wrong))

    return ValidationResult(
        True, people_present=payload["people_present"], uncertain=payload["uncertain"],
        entries=payload["detections"])


def validate_entry(entry) -> tuple[dict | None, str]:
    """Check one detection entry. Returns ``(usable_entry, reason_if_rejected)``.

    Coordinates are checked against the 0-1000 normalised range the prompt
    demands, before any conversion to pixels: a value of 1600 is a protocol
    violation, and silently clamping it would turn a model error into a
    plausible-looking box in the wrong place.
    """
    if not isinstance(entry, dict):
        return None, f"entry is {type(entry).__name__}, not an object"

    kind = entry.get("kind")
    if not isinstance(kind, str):
        return None, "kind is missing or not a string"
    if kind not in ALLOWED_KINDS:
        return None, f"kind {kind!r} is not one of the allowed values"

    box = entry.get("box_2d")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None, "box_2d is missing or does not have four values"
    values = []
    for value in box:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, "box_2d contains a non-numeric value"
        if value != value or abs(value) == float("inf"):
            return None, "box_2d contains a non-finite value"
        if not 0 <= value <= 1000:
            return None, f"box_2d value {value} is outside the 0-1000 range"
        values.append(float(value))

    ymin, xmin, ymax, xmax = values
    if ymin == ymax or xmin == xmax:
        return None, "box_2d has zero area"

    confidence = entry.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return None, "confidence is missing or not a number"
    if not 0.0 <= float(confidence) <= 1.0:
        return None, f"confidence {confidence} is outside 0-1"

    note = entry.get("note", "")
    if not isinstance(note, str):
        note = ""

    return {"kind": kind, "box_2d": values, "confidence": float(confidence),
            "note": note[:120]}, ""
