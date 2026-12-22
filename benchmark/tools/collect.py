"""Register a licensed, non-client image into the evaluation set.

    python benchmark/tools/collect.py add \
        --file ~/downloads/rooftop-unit.jpg \
        --scenario rooftop-install \
        --source-url https://commons.wikimedia.org/wiki/File:Example.jpg \
        --licence "CC BY-SA 4.0" \
        --attribution "A. Photographer, via Wikimedia Commons" \
        --provenance open_licence \
        --non-client-confirmed-by "Omar Qatu, 2026-12-22"

    python benchmark/tools/collect.py status
    python benchmark/tools/collect.py freeze

Every required field must be given explicitly. In particular
``--non-client-confirmed-by`` has no default and cannot be inferred: a
photograph of unknown origin is **not** evidence that it is not a client
photograph, and a tool that assumed otherwise would quietly undo the one rule
that protects Opal's material. Somebody has to put their name to it.

The file is copied into the collection, hashed, and recorded. Nothing is
downloaded here: fetching is a separate, deliberate act, and the licences have
to be read by a person anyway.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness.guards import AuthorisationError, assert_not_client_material  # noqa: E402

PROVENANCE = ("open_licence", "synthetic", "operator_owned")
SCENARIOS = (
    "rooftop-install", "rooftop-distant", "technician-closeup", "technician-occluded",
    "delivery-vehicle", "vehicle-plate-angled", "crane-lift", "warehouse-racking",
    "warehouse-clean", "outdoor-condensers", "glass-reflection", "metal-reflection",
    "clean-equipment", "clean-plantroom", "low-light", "backlit", "phone-snapshot",
    "paperwork", "group-of-workers", "screen-visible",
)
#: What the pilot subset should contain, by scenario. Collection is tracked
#: against this so gaps are visible while there is still time to fill them.
PILOT_TARGET = {name: 2 for name in SCENARIOS}


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_registry(root: Path) -> dict:
    path = root / "registry.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"images": []}


def save_registry(root: Path, registry: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "registry.json").write_text(
        json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8")


def add(arguments) -> int:
    source = Path(arguments.file).expanduser().resolve()
    if not source.is_file():
        print(f"{source} is not a file")
        return 2
    try:
        assert_not_client_material(source)
    except AuthorisationError as refusal:
        print(f"refused: {refusal}")
        return 2

    if arguments.provenance == "open_licence" and not arguments.licence:
        print("--licence is required for open_licence material")
        return 2
    if arguments.provenance == "operator_owned" and not arguments.consent_reference:
        print("--consent-reference is required for operator_owned material")
        return 2
    if not arguments.non_client_confirmed_by:
        print("--non-client-confirmed-by is required. An image of unknown origin is "
              "not evidence that it is not a client photograph; somebody must confirm it.")
        return 2

    root = Path(arguments.root)
    images_dir = root / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    registry = load_registry(root)

    digest = file_hash(source)
    for existing in registry["images"]:
        if existing["sha256"] == digest:
            print(f"already registered as {existing['image_id']} "
                  f"({existing['file']}); nothing added")
            return 1

    index = len(registry["images"])
    name = f"ev-{index:03d}-{arguments.scenario}{source.suffix.lower()}"
    shutil.copy2(source, images_dir / name)

    entry = {
        "image_id": f"ev-{index:03d}",
        "file": f"images/{name}",
        "tier": arguments.tier,
        "scenario": arguments.scenario,
        "provenance": arguments.provenance,
        "client_photograph": False,
        "non_client_confirmed_by": arguments.non_client_confirmed_by,
        "confirmed_on": date.today().isoformat(),
        "licence": arguments.licence,
        "attribution": arguments.attribution,
        "source_url": arguments.source_url,
        "consent_reference": arguments.consent_reference,
        "sha256": digest,
        "split": arguments.split,
        "verified_by": "",
        "objects": [],
    }
    registry["images"].append(entry)
    save_registry(root, registry)
    print(f"added {entry['image_id']} ({arguments.scenario}, {arguments.split})")
    print(f"  sha256 {digest}")
    return 0


def status(arguments) -> int:
    root = Path(arguments.root)
    registry = load_registry(root)
    images = registry["images"]
    by_scenario: dict[str, int] = {}
    for entry in images:
        by_scenario[entry["scenario"]] = by_scenario.get(entry["scenario"], 0) + 1

    print(f"collected: {len(images)} image(s) in {root}")
    print(f"dev: {sum(1 for e in images if e['split'] == 'dev')}  "
          f"held-out: {sum(1 for e in images if e['split'] == 'heldout')}")
    print(f"annotated: {sum(1 for e in images if e['objects'])}  "
          f"human-verified: {sum(1 for e in images if e.get('verified_by'))}")
    print("\nscenario coverage against the pilot target:")
    missing = 0
    for scenario in SCENARIOS:
        have, want = by_scenario.get(scenario, 0), PILOT_TARGET[scenario]
        missing += max(0, want - have)
        mark = "ok " if have >= want else "   "
        print(f"  {mark} {scenario:<24} {have}/{want}")
    print(f"\nstill needed for the 40-image pilot: {missing}")
    return 0


def freeze(arguments) -> int:
    """Write the pilot manifest from the registry and print its hash."""
    root = Path(arguments.root)
    registry = load_registry(root)
    chosen = [e for e in registry["images"] if e["split"] == "dev"][:arguments.count]
    problems = []
    if len(chosen) < arguments.count:
        problems.append(f"only {len(chosen)} dev images, need {arguments.count}")
    for entry in chosen:
        if not entry["objects"]:
            problems.append(f"{entry['image_id']}: no annotations")
        if arguments.require_verified and not entry.get("verified_by"):
            problems.append(f"{entry['image_id']}: not human-verified")
    if problems:
        print("cannot freeze:")
        for problem in problems[:10]:
            print(f"  - {problem}")
        return 2

    manifest = {"dataset": "opal-field-gallery-pilot", "frozen_on": date.today().isoformat(),
                "images": chosen}
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(f"wrote {path} with {len(chosen)} images")
    print(f"manifest sha256: {digest}")
    print(f"\nrun the pilot against exactly this set:\n"
          f"  python benchmark/tools/pilot.py --simulate --manifest {path} "
          f"--expect-hash {digest}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default="benchmark/datasets/evaluation")
    sub = parser.add_subparsers(dest="command", required=True)

    adder = sub.add_parser("add")
    adder.add_argument("--file", required=True)
    adder.add_argument("--scenario", required=True, choices=SCENARIOS)
    adder.add_argument("--provenance", required=True, choices=PROVENANCE)
    adder.add_argument("--non-client-confirmed-by", required=True,
                       help="who confirms this is not a client photograph, and when")
    adder.add_argument("--licence", default="")
    adder.add_argument("--attribution", default="")
    adder.add_argument("--source-url", default="")
    adder.add_argument("--consent-reference", default="")
    adder.add_argument("--tier", default="A")
    adder.add_argument("--split", default="dev", choices=["dev", "heldout"])
    adder.set_defaults(func=add)

    reporter = sub.add_parser("status")
    reporter.set_defaults(func=status)

    freezer = sub.add_parser("freeze")
    freezer.add_argument("--count", type=int, default=40)
    freezer.add_argument("--require-verified", action="store_true", default=True)
    freezer.add_argument("--no-require-verified", dest="require_verified",
                         action="store_false")
    freezer.set_defaults(func=freeze)

    arguments = parser.parse_args(argv)
    return arguments.func(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
