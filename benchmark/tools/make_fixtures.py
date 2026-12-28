"""Generate synthetic fixtures that exercise the harness end to end.

**These are not the evaluation set.** They are rendered shapes with known
coordinates, and they prove that the harness measures correctly: that boxes
survive resizing and tiling, that EXIF orientation is honoured, that coverage
and leak counting work, and that a deliberately missed object is reported as a
leak rather than quietly passing.

They say nothing about whether any model can detect a real face. The real
evaluation set is assembled by hand under benchmark/PROTOCOL.md.

Every fixture is marked ``provenance: synthetic`` and depicts no real person,
vehicle or place, so the authorisation guards accept it while Opal's approval
for client photographs is still pending.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw

#: Face heights as a fraction of image height, one per size band in metrics.py.
SIZE_TARGETS = {"small": 0.018, "medium": 0.05, "large": 0.13}


def _equipment_scene(draw: ImageDraw.ImageDraw, width: int, height: int,
                     random_source: random.Random) -> None:
    """A rooftop-ish backdrop: sky, slab, two condenser boxes, pipe runs.

    Busy enough that a detector cannot succeed by finding the only object in a
    blank frame, and textured enough that a redaction defect outside the boxes
    would show up in the pixel comparison.
    """
    draw.rectangle([0, 0, width, int(height * 0.45)], fill=(168, 186, 204))
    draw.rectangle([0, int(height * 0.45), width, height], fill=(122, 120, 116))
    for _ in range(140):
        x, y = random_source.randint(0, width), random_source.randint(int(height * 0.45), height)
        shade = random_source.randint(95, 150)
        draw.ellipse([x, y, x + 6, y + 4], fill=(shade, shade - 3, shade - 6))
    for index in range(2):
        left = int(width * (0.12 + index * 0.42))
        top = int(height * 0.40)
        right, bottom = left + int(width * 0.26), top + int(height * 0.30)
        draw.rectangle([left, top, right, bottom], fill=(196, 198, 201), outline=(70, 72, 75), width=3)
        for line in range(10):                      # grille slats
            y = top + int((bottom - top) * (line + 1) / 12)
            draw.line([left + 8, y, right - 8, y], fill=(150, 152, 156), width=2)
        draw.ellipse([left + int(width * 0.06), top + int(height * 0.06),
                      left + int(width * 0.20), top + int(height * 0.20)],
                     outline=(60, 62, 66), width=4)
    draw.line([int(width * 0.38), int(height * 0.62), int(width * 0.54), int(height * 0.62)],
              fill=(214, 198, 170), width=9)
    draw.line([int(width * 0.38), int(height * 0.67), int(width * 0.54), int(height * 0.67)],
              fill=(214, 198, 170), width=9)


def _draw_face(draw: ImageDraw.ImageDraw, cx: float, cy: float, box_height: float) -> list[float]:
    box_width = box_height * 0.78
    left, top = cx - box_width / 2, cy - box_height / 2
    right, bottom = cx + box_width / 2, cy + box_height / 2
    draw.ellipse([left, top, right, bottom], fill=(206, 170, 142), outline=(120, 92, 74))
    eye_y = top + box_height * 0.38
    radius = max(1.0, box_width * 0.08)
    for offset in (-box_width * 0.20, box_width * 0.20):
        draw.ellipse([cx + offset - radius, eye_y - radius, cx + offset + radius, eye_y + radius],
                     fill=(40, 38, 40))
    draw.arc([cx - box_width * 0.25, cy + box_height * 0.05,
              cx + box_width * 0.25, cy + box_height * 0.34], 200, 340, fill=(120, 70, 66),
             width=max(1, int(box_height * 0.04)))
    return [left, top, right, bottom]


def _draw_plate(draw: ImageDraw.ImageDraw, cx: float, cy: float, plate_width: float,
                random_source: random.Random) -> list[float]:
    plate_height = plate_width * 0.32
    left, top = cx - plate_width / 2, cy - plate_height / 2
    right, bottom = cx + plate_width / 2, cy + plate_height / 2
    draw.rectangle([left, top, right, bottom], fill=(242, 242, 238), outline=(40, 40, 44), width=2)
    digits = "".join(str(random_source.randint(0, 9)) for _ in range(5))
    step = plate_width / 7.0
    for index, _ in enumerate(digits):
        x = left + step * (index + 1)
        draw.line([x, top + plate_height * 0.25, x, bottom - plate_height * 0.25],
                  fill=(30, 30, 36), width=max(1, int(plate_height * 0.16)))
    return [left, top, right, bottom]


def build(output_dir: Path, *, count: int = 12, seed: int = 20261222,
          size: tuple[int, int] = (2400, 1800)) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    random_source = random.Random(seed)
    width, height = size
    entries = []

    for index in range(count):
        image = Image.new("RGB", size)
        draw = ImageDraw.Draw(image)
        _equipment_scene(draw, width, height, random_source)
        objects = []

        if index % 4 == 3:
            kind_plan = []                       # clean control: equipment only
        elif index % 4 == 0:
            kind_plan = [("face", "small"), ("licence_plate", "medium")]
        elif index % 4 == 1:
            kind_plan = [("face", "medium"), ("face", "small")]
        else:
            kind_plan = [("face", "large"), ("licence_plate", "small"), ("face", "small")]

        for kind, band in kind_plan:
            cx = random_source.uniform(width * 0.10, width * 0.90)
            cy = random_source.uniform(height * 0.30, height * 0.88)
            if kind == "face":
                box = _draw_face(draw, cx, cy, height * SIZE_TARGETS[band])
            else:
                box = _draw_plate(draw, cx, cy, height * SIZE_TARGETS[band] * 2.6, random_source)
            box = [max(0.0, box[0]), max(0.0, box[1]),
                   min(float(width), box[2]), min(float(height), box[3])]
            if box[2] - box[0] < 2 or box[3] - box[1] < 2:
                continue
            objects.append({"kind": kind, "box": [round(v, 2) for v in box], "size": band})

        # One fixture carries an EXIF orientation tag, so the orientation path is
        # exercised rather than assumed. Pillow writes tag 0x0112 = 6 (rotate 90 CW).
        rotated = index == 2
        name = f"fixture-{index:03d}.jpg"
        if rotated:
            exif = image.getexif()
            exif[0x0112] = 6
            # Orientation 6 means "rotate 90 degrees clockwise to display", so the
            # buffer we store must be the display image turned anticlockwise.
            # Getting this backwards leaves the pixels 180 degrees out from the
            # ground-truth boxes while the dimensions still look right -- exactly
            # the silent failure the orientation test guards against.
            image.rotate(90, expand=True).save(output_dir / name, quality=95, exif=exif)
        else:
            image.save(output_dir / name, quality=95)

        entries.append({
            "image_id": f"fx-{index:03d}", "file": name, "tier": "F",
            "provenance": "synthetic", "client_photograph": False,
            "licence": "generated by benchmark/tools/make_fixtures.py",
            "note": "harness self-test fixture; EXIF orientation 6" if rotated else
                    "harness self-test fixture",
            "objects": objects,
        })

    manifest = {
        "dataset": "harness-self-test-fixtures",
        "purpose": "Proves the harness measures correctly. Not an evaluation of any model.",
        "created": "2026-12-22",
        "images": entries,
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="benchmark/datasets/fixtures", type=Path)
    parser.add_argument("--count", type=int, default=12)
    parser.add_argument("--seed", type=int, default=20261222)
    arguments = parser.parse_args()
    path = build(arguments.out, count=arguments.count, seed=arguments.seed)
    print(f"wrote {path}")
