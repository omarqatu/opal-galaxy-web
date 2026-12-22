"""Loading and validating the evaluation set.

Ground truth is drawn by a person, in pixels, on the **EXIF-corrected** image.
That last point is the one that goes wrong quietly: if an annotator marks a box
on a viewer that honours the orientation tag and the harness reads the raw
buffer, every coordinate is rotated. So the loader applies the orientation
first and validates boxes against the oriented dimensions, and refuses a
manifest whose boxes fall outside them.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .guards import load_manifest
from .metrics import size_class
from .redact import load_oriented


@dataclass
class GroundTruthObject:
    kind: str
    box: tuple[float, float, float, float]
    size: str
    note: str = ""


@dataclass
class EvaluationImage:
    image_id: str
    path: Path
    tier: str                 # A = real open-licence, B = composite, C = clean control
    provenance: str
    licence: str
    objects: list[GroundTruthObject]
    width: int
    height: int
    #: "dev" or "heldout". Entries without one count as development data, so a
    #: manifest written without splits in mind never silently contributes to a
    #: held-out result.
    split: str = "dev"

    @property
    def is_clean_control(self) -> bool:
        return not [o for o in self.objects if o.kind != "person"]


class DatasetError(ValueError):
    pass


def load(manifest_path: str | Path, *, split: str | None = None) -> list[EvaluationImage]:
    """Load a manifest, optionally restricted to one split.

    Held-out data is kept apart from development data so that thresholds tuned
    while looking at results are not then validated on the same images. An entry
    with no ``split`` counts as development data, which is the safe default: it
    means a manifest written without thinking about splits never silently
    contributes to a held-out result.
    """
    manifest_path = Path(manifest_path)
    manifest = load_manifest(manifest_path)          # authorisation guards run here
    base = manifest_path.parent
    images: list[EvaluationImage] = []

    for entry in manifest.get("images", []):
        if split is not None and entry.get("split", "dev") != split:
            continue
        path = (base / entry["file"]).resolve()
        if not path.exists():
            raise DatasetError(f"{entry['image_id']}: file not found at {path}")
        with load_oriented(path) as oriented:
            width, height = oriented.size

        objects = []
        for raw in entry.get("objects", []):
            box = tuple(float(v) for v in raw["box"])
            if len(box) != 4:
                raise DatasetError(f"{entry['image_id']}: box must have four values")
            if box[0] >= box[2] or box[1] >= box[3]:
                raise DatasetError(f"{entry['image_id']}: degenerate box {box}")
            if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
                raise DatasetError(
                    f"{entry['image_id']}: box {box} falls outside the EXIF-corrected "
                    f"image ({width}x{height}). Annotate on the oriented image.")
            objects.append(GroundTruthObject(
                kind=raw["kind"], box=box,
                size=raw.get("size") or size_class(box, height),
                note=raw.get("note", "")))

        images.append(EvaluationImage(
            image_id=entry["image_id"], path=path, tier=entry.get("tier", "A"),
            provenance=entry["provenance"], licence=entry.get("licence", ""),
            objects=objects, width=width, height=height))

    return images


def _counts(images, key) -> dict:
    counts: dict[str, int] = {}
    for image in images:
        counts[key(image)] = counts.get(key(image), 0) + 1
    return counts


def describe(images: list[EvaluationImage]) -> dict:
    """Counts the report needs: how many of each kind, at each size, in each tier."""
    by_tier: dict[str, int] = {}
    by_kind_size: dict[str, dict[str, int]] = {}
    for image in images:
        by_tier[image.tier] = by_tier.get(image.tier, 0) + 1
        for obj in image.objects:
            by_kind_size.setdefault(obj.kind, {}).setdefault(obj.size, 0)
            by_kind_size[obj.kind][obj.size] += 1
    return {
        "images": len(images),
        "clean_controls": sum(1 for i in images if i.is_clean_control),
        "objects": sum(len(i.objects) for i in images),
        "by_tier": by_tier,
        "by_split": _counts(images, lambda i: i.split),
        "by_kind_and_size": by_kind_size,
    }
