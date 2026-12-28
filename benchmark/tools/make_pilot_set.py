"""Generate the 40-image synthetic pilot set.

    python benchmark/tools/make_pilot_set.py --out benchmark/datasets/pilot

**These are rendered scenes, not photographs.** Every entry is marked
``provenance: synthetic`` and depicts no real person, vehicle, plate or place.
They exist so the pilot's plumbing -- scope checks, geometry, redaction,
scoring, budget, resume -- can be exercised end to end at the real scale,
offline and free, before a single paid request.

They do **not** measure whether any model can detect a real face. Rendered
ellipses are not faces, and no detection number from this set means anything
about Gemini. Licensed photographs must replace them before the paid pilot;
`benchmark/datasets/README.md` records that workflow and the blockers.

Scenario coverage follows the brief: rooftop installations, technicians around
equipment, delivery vehicles and cranes, warehouses, outdoor installations,
small and distant faces, partial occlusion, reflections in glass and metal,
small and angled plates, clean equipment-only frames, difficult lighting, and
phone-camera rendering.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE_TARGETS = {"tiny": 0.012, "small": 0.022, "medium": 0.05, "large": 0.13}

SCENARIOS = [
    # (name, backdrop, plan) -- plan entries are (kind, size_key, modifier)
    ("rooftop-install",      "rooftop",   [("face", "medium", None), ("face", "small", None)]),
    ("rooftop-distant",      "rooftop",   [("face", "tiny", None), ("face", "tiny", None)]),
    ("technician-closeup",   "plantroom", [("face", "large", None)]),
    ("technician-occluded",  "plantroom", [("face", "medium", "occluded"),
                                           ("person", "large", None)]),
    ("delivery-vehicle",     "yard",      [("licence_plate", "medium", None),
                                           ("face", "small", None)]),
    ("vehicle-plate-angled", "yard",      [("licence_plate", "small", "angled")]),
    ("crane-lift",           "yard",      [("person", "medium", None),
                                           ("face", "tiny", None)]),
    ("warehouse-racking",    "warehouse", [("face", "small", None),
                                           ("id_badge", "small", None)]),
    ("warehouse-clean",      "warehouse", []),
    ("outdoor-condensers",   "outdoor",   [("face", "small", None)]),
    ("glass-reflection",     "glass",     [("face", "medium", "reflected")]),
    ("metal-reflection",     "plantroom", [("face", "small", "reflected")]),
    ("clean-equipment",      "rooftop",   []),
    ("clean-plantroom",      "plantroom", []),
    ("low-light",            "plantroom", [("face", "medium", "dark")]),
    ("backlit",              "outdoor",   [("face", "medium", "backlit")]),
    ("phone-snapshot",       "warehouse", [("face", "small", "phone"),
                                           ("licence_plate", "small", "phone")]),
    ("paperwork",            "plantroom", [("document", "medium", None),
                                           ("face", "small", None)]),
    ("group-of-workers",     "outdoor",   [("face", "small", None), ("face", "small", None),
                                           ("face", "tiny", None)]),
    ("screen-visible",       "plantroom", [("screen", "medium", None)]),
]


def _sky_and_slab(draw, width, height, rng, sky, slab):
    draw.rectangle([0, 0, width, int(height * 0.45)], fill=sky)
    draw.rectangle([0, int(height * 0.45), width, height], fill=slab)
    for _ in range(160):
        x, y = rng.randint(0, width), rng.randint(int(height * 0.45), height)
        shade = rng.randint(95, 150)
        draw.ellipse([x, y, x + 6, y + 4], fill=(shade, shade - 3, shade - 6))


def _condenser(draw, left, top, right, bottom, rng):
    draw.rectangle([left, top, right, bottom], fill=(196, 198, 201),
                   outline=(70, 72, 75), width=3)
    for line in range(10):
        y = top + int((bottom - top) * (line + 1) / 12)
        draw.line([left + 8, y, right - 8, y], fill=(150, 152, 156), width=2)
    radius = min(right - left, bottom - top) * 0.3
    cx, cy = (left + right) / 2, top + (bottom - top) * 0.35
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius],
                 outline=(60, 62, 66), width=4)
    for spoke in range(6):
        angle = spoke * math.pi / 3
        draw.line([cx, cy, cx + radius * 0.9 * math.cos(angle),
                   cy + radius * 0.9 * math.sin(angle)], fill=(90, 92, 96), width=3)


def backdrop(draw, kind, width, height, rng):
    if kind == "rooftop":
        _sky_and_slab(draw, width, height, rng, (168, 186, 204), (122, 120, 116))
        for index in range(2):
            left = int(width * (0.10 + index * 0.44))
            _condenser(draw, left, int(height * 0.40), left + int(width * 0.28),
                       int(height * 0.72), rng)
        for y in (0.62, 0.68):
            draw.line([int(width * 0.38), int(height * y), int(width * 0.56),
                       int(height * y)], fill=(214, 198, 170), width=9)
    elif kind == "plantroom":
        draw.rectangle([0, 0, width, height], fill=(96, 100, 104))
        for index in range(6):
            x = int(width * (0.05 + index * 0.16))
            draw.rectangle([x, int(height * 0.1), x + int(width * 0.10), height],
                           fill=(120 + index * 4, 122, 126), outline=(60, 62, 66), width=2)
        for index in range(5):
            y = int(height * (0.15 + index * 0.18))
            draw.line([0, y, width, y], fill=(150, 146, 138), width=11)
            draw.line([0, y + 14, width, y + 14], fill=(70, 72, 76), width=3)
    elif kind == "yard":
        _sky_and_slab(draw, width, height, rng, (182, 196, 210), (108, 108, 110))
        draw.rectangle([int(width * 0.08), int(height * 0.42), int(width * 0.62),
                        int(height * 0.80)], fill=(208, 210, 214), outline=(50, 52, 56), width=4)
        draw.rectangle([int(width * 0.62), int(height * 0.52), int(width * 0.80),
                        int(height * 0.80)], fill=(176, 180, 186), outline=(50, 52, 56), width=4)
        for cx in (0.22, 0.52, 0.72):
            draw.ellipse([int(width * cx) - 38, int(height * 0.76), int(width * cx) + 38,
                          int(height * 0.86)], fill=(38, 38, 42))
    elif kind == "warehouse":
        draw.rectangle([0, 0, width, height], fill=(128, 128, 132))
        draw.rectangle([0, int(height * 0.78), width, height], fill=(146, 142, 136))
        for index in range(4):
            x = int(width * (0.06 + index * 0.24))
            draw.rectangle([x, int(height * 0.18), x + int(width * 0.17), int(height * 0.78)],
                           fill=(158, 142, 96), outline=(70, 62, 44), width=3)
            for shelf in range(3):
                y = int(height * (0.32 + shelf * 0.16))
                draw.line([x, y, x + int(width * 0.17), y], fill=(90, 80, 58), width=6)
    elif kind == "glass":
        draw.rectangle([0, 0, width, height], fill=(142, 158, 170))
        for index in range(4):
            x = int(width * (0.04 + index * 0.24))
            draw.rectangle([x, int(height * 0.08), x + int(width * 0.21), int(height * 0.92)],
                           fill=(158, 176, 190), outline=(96, 108, 118), width=5)
            draw.polygon([(x, int(height * 0.08)), (x + int(width * 0.21), int(height * 0.30)),
                          (x + int(width * 0.21), int(height * 0.08))], fill=(192, 208, 220))
    else:  # outdoor
        _sky_and_slab(draw, width, height, rng, (196, 212, 226), (134, 142, 118))
        _condenser(draw, int(width * 0.55), int(height * 0.44), int(width * 0.88),
                   int(height * 0.74), rng)
        for x in range(0, width, 60):
            draw.line([x, int(height * 0.45), x, int(height * 0.52)], fill=(104, 112, 92), width=4)


def draw_face(draw, cx, cy, box_height, modifier=None):
    box_width = box_height * 0.78
    left, top = cx - box_width / 2, cy - box_height / 2
    right, bottom = cx + box_width / 2, cy + box_height / 2
    skin = (206, 170, 142)
    if modifier == "reflected":
        skin = (178, 186, 190)
    elif modifier == "dark":
        skin = (96, 80, 70)
    elif modifier == "backlit":
        skin = (120, 108, 100)
    draw.ellipse([left, top, right, bottom], fill=skin, outline=(120, 92, 74))
    eye_y = top + box_height * 0.38
    radius = max(1.0, box_width * 0.08)
    for offset in (-box_width * 0.20, box_width * 0.20):
        draw.ellipse([cx + offset - radius, eye_y - radius, cx + offset + radius,
                      eye_y + radius], fill=(40, 38, 40))
    draw.arc([cx - box_width * 0.25, cy + box_height * 0.05, cx + box_width * 0.25,
              cy + box_height * 0.34], 200, 340, fill=(120, 70, 66),
             width=max(1, int(box_height * 0.04)))
    if modifier == "occluded":
        # A pipe crossing the lower half of the face.
        draw.rectangle([left - box_width * 0.4, cy + box_height * 0.10,
                        right + box_width * 0.4, cy + box_height * 0.34],
                       fill=(150, 146, 138), outline=(70, 72, 76))
    return [left, top, right, bottom]


def draw_plate(draw, cx, cy, plate_width, rng, modifier=None):
    plate_height = plate_width * 0.32
    left, top = cx - plate_width / 2, cy - plate_height / 2
    right, bottom = cx + plate_width / 2, cy + plate_height / 2
    if modifier == "angled":
        skew = plate_height * 0.55
        draw.polygon([(left, top), (right, top + skew), (right, bottom + skew), (left, bottom)],
                     fill=(242, 242, 238), outline=(40, 40, 44))
        bottom += skew
    else:
        draw.rectangle([left, top, right, bottom], fill=(242, 242, 238),
                       outline=(40, 40, 44), width=2)
    step = plate_width / 7.0
    for index in range(5):
        x = left + step * (index + 1)
        offset = (plate_height * 0.55 * (x - left) / plate_width) if modifier == "angled" else 0
        draw.line([x, top + plate_height * 0.25 + offset, x, top + plate_height * 0.78 + offset],
                  fill=(30, 30, 36), width=max(1, int(plate_height * 0.16)))
    return [left, top, right, bottom]


def draw_rect_object(draw, kind, cx, cy, box_height):
    if kind == "id_badge":
        w, h = box_height * 0.7, box_height
        fill, outline = (236, 238, 242), (90, 96, 104)
    elif kind == "document":
        w, h = box_height * 0.75, box_height
        fill, outline = (248, 246, 240), (120, 118, 112)
    else:  # screen
        w, h = box_height * 1.5, box_height
        fill, outline = (40, 54, 72), (20, 22, 26)
    left, top, right, bottom = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    draw.rectangle([left, top, right, bottom], fill=fill, outline=outline, width=3)
    for line in range(4):
        y = top + h * (0.22 + line * 0.18)
        draw.line([left + w * 0.12, y, right - w * 0.12, y],
                  fill=(150, 200, 230) if kind == "screen" else (120, 124, 130),
                  width=max(1, int(h * 0.05)))
    return [left, top, right, bottom]


def draw_person(draw, cx, cy, height_px):
    width_px = height_px * 0.38
    draw.rectangle([cx - width_px / 2, cy - height_px / 2, cx + width_px / 2, cy + height_px / 2],
                   fill=(214, 148, 42), outline=(120, 82, 20), width=3)
    return [cx - width_px / 2, cy - height_px / 2, cx + width_px / 2, cy + height_px / 2]


def _camera_variation(image: Image.Image, rng: random.Random) -> None:
    """Exposure, white balance and sensor grain, varied per frame."""
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for _ in range(rng.randint(400, 900)):
        x, y = rng.randrange(width), rng.randrange(height)
        shade = rng.randint(-18, 18)
        pixel = image.getpixel((x, y))
        draw.point((x, y), fill=tuple(max(0, min(255, c + shade)) for c in pixel))
    gain = rng.uniform(0.92, 1.08)
    warmth = rng.uniform(0.96, 1.04)
    image.paste(Image.eval(image.copy(), lambda v: int(max(0, min(255, v * gain)))))
    red, green, blue = image.split()
    image.paste(Image.merge("RGB", (
        Image.eval(red, lambda v: int(max(0, min(255, v * warmth)))), green,
        Image.eval(blue, lambda v: int(max(0, min(255, v / warmth)))))))


def build(out_dir: Path, *, count: int = 40, seed: int = 20261223,
          size: tuple[int, int] = (3000, 2250)) -> Path:
    images_dir = out_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    width, height = size
    entries = []

    for index in range(count):
        name_hint, scene, plan = SCENARIOS[index % len(SCENARIOS)]
        image = Image.new("RGB", size)
        draw = ImageDraw.Draw(image)
        backdrop(draw, scene, width, height, rng)
        objects = []

        for kind, size_key, modifier in plan:
            cx = rng.uniform(width * 0.12, width * 0.88)
            cy = rng.uniform(height * 0.32, height * 0.80)
            target = height * SIZE_TARGETS[size_key]
            if kind == "face":
                box = draw_face(draw, cx, cy, target, modifier)
            elif kind == "licence_plate":
                box = draw_plate(draw, cx, cy, target * 2.6, rng, modifier)
            elif kind == "person":
                box = draw_person(draw, cx, cy, target * 3.2)
            else:
                box = draw_rect_object(draw, kind, cx, cy, target)
            box = [max(0.0, box[0]), max(0.0, box[1]),
                   min(float(width), box[2]), min(float(height), box[3])]
            if box[2] - box[0] < 2 or box[3] - box[1] < 2:
                continue
            fraction = (box[3] - box[1]) / height
            objects.append({
                "kind": kind, "box": [round(v, 2) for v in box],
                "size": "small" if fraction < 0.03 else ("medium" if fraction < 0.08 else "large"),
                "note": modifier or ""})

        # Per-image camera variation. Without it, two frames of a scenario whose
        # backdrop ignores the RNG (the clean warehouse and plant room draw no
        # random elements) come out byte-identical, and the pilot's duplicate
        # check rightly refuses the set -- which is how this was found.
        _camera_variation(image, rng)

        modifiers = {m for _, _, m in plan if m}
        if "dark" in modifiers:
            image = Image.eval(image, lambda v: int(v * 0.42))
        if "backlit" in modifiers:
            glare = Image.new("RGB", size, (255, 250, 230))
            image = Image.blend(image, glare, 0.28)
        if "phone" in modifiers:
            image = image.filter(ImageFilter.GaussianBlur(0.8))

        file_name = f"pilot-{index:03d}-{name_hint}.jpg"
        quality = 72 if "phone" in modifiers else 92
        image.save(images_dir / file_name, quality=quality)
        digest = hashlib.sha256((images_dir / file_name).read_bytes()).hexdigest()

        entries.append({
            "image_id": f"pilot-{index:03d}",
            "file": f"images/{file_name}",
            "tier": "F-synthetic",
            "scenario": name_hint,
            "provenance": "synthetic",
            "client_photograph": False,
            "non_client_confirmed_by": "generated by benchmark/tools/make_pilot_set.py",
            "licence": "generated for this benchmark; depicts no real person or place",
            "attribution": "",
            "source_url": "",
            "sha256": digest,
            "split": "dev",
            "verified_by": "",
            "note": "SYNTHETIC rendering, not a photograph. Plumbing only: no detection "
                    "result from this image says anything about a real model.",
            "objects": objects,
        })

    manifest = {
        "dataset": "opal-field-gallery-pilot-synthetic",
        "created": "2026-12-22",
        "purpose": "Exercise the pilot end to end offline. NOT a measurement of any model.",
        "warning": "Synthetic renderings. Replace with licensed photographs before "
                   "any paid run.",
        "images": entries,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                             encoding="utf-8")
    return manifest_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("benchmark/datasets/pilot"))
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--seed", type=int, default=20261223)
    arguments = parser.parse_args()
    path = build(arguments.out, count=arguments.count, seed=arguments.seed)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(f"wrote {path}")
    print(f"manifest sha256: {digest}")
