"""The pilot run, with its approved scope enforced rather than described.

    python benchmark/tools/pilot.py --simulate          # offline, free
    python benchmark/tools/pilot.py --execute --budget-approved YYYY-MM-DD:omar

The approved scope is: exactly 40 unique, human-verified development images;
``edge1536`` only; the three candidate models in sequence; two passes per image;
one shared $2 ledger; separate output directories per model.

Every one of those is checked here and the run refuses to start if any does not
hold. A scope written in a report is a description; a scope checked before the
first request is a control. The ``--images`` argument on the main CLI fed the
cost *estimator* only and never limited a real run, which is exactly the kind of
gap this file closes.

Nothing here can start a paid run by itself: ``--execute`` additionally requires
the dated approval token, and the ledger stops the run at its ceiling.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness import dataset, report  # noqa: E402
from benchmark.harness.budget import estimate_run  # noqa: E402
from benchmark.harness.config import CANDIDATE_MODELS  # noqa: E402
from benchmark.harness.ledger import BudgetExceeded, BudgetLedger, NullLedger  # noqa: E402
from benchmark.harness.pipeline import PipelineSettings  # noqa: E402
from benchmark.harness.redact import RedactionSettings  # noqa: E402
from benchmark.harness.runner import run_matrix  # noqa: E402
from benchmark.harness.store import ResultStore  # noqa: E402

PILOT_IMAGES = 40
PILOT_STRATEGY = "edge1536"
PILOT_SPLIT = "dev"
PILOT_TWO_PASS = True
PILOT_BUDGET_USD = 2.00
PILOT_MODELS = [CANDIDATE_MODELS["cheap"], CANDIDATE_MODELS["strong"],
                CANDIDATE_MODELS["detection_reference"]]
BLIND_REVIEW_SUBSET = 8


class ScopeError(RuntimeError):
    """The run does not match what was approved. Nothing is executed."""


def manifest_hash(path: Path) -> str:
    """SHA-256 of the manifest bytes, so the frozen set is provably the one run."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_scope(manifest_path: Path, *, expect_hash: str | None = None,
                require_verified: bool = True) -> dict:
    """Refuse anything that is not the approved pilot set."""
    problems: list[str] = []
    actual_hash = manifest_hash(manifest_path)
    if expect_hash and actual_hash != expect_hash:
        problems.append(
            f"manifest hash {actual_hash[:16]}… does not match the frozen "
            f"{expect_hash[:16]}…; the set has changed since it was approved")

    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = raw.get("images", [])

    held_out = [e["image_id"] for e in entries if e.get("split", "dev") != PILOT_SPLIT]
    if held_out:
        problems.append(f"{len(held_out)} held-out image(s) in the pilot manifest: "
                        f"{held_out[:5]}")

    if len(entries) != PILOT_IMAGES:
        problems.append(f"{len(entries)} images in the manifest; the pilot is exactly "
                        f"{PILOT_IMAGES}")

    ids = [e["image_id"] for e in entries]
    if len(set(ids)) != len(ids):
        problems.append("duplicate image_id values")
    files = [e["file"] for e in entries]
    if len(set(files)) != len(files):
        problems.append("duplicate file names")

    base = manifest_path.parent
    hashes: dict[str, str] = {}
    for entry in entries:
        path = base / entry["file"]
        if not path.exists():
            problems.append(f"{entry['image_id']}: file missing")
            continue
        digest = file_hash(path)
        if digest in hashes:
            problems.append(f"{entry['image_id']} is byte-identical to {hashes[digest]}")
        hashes[digest] = entry["image_id"]
        recorded = entry.get("sha256")
        if recorded and recorded != digest:
            problems.append(f"{entry['image_id']}: file has changed since it was recorded")
        if entry.get("client_photograph") is not False:
            problems.append(f"{entry['image_id']}: client_photograph is not explicitly false")
        if require_verified and not entry.get("verified_by"):
            problems.append(f"{entry['image_id']}: no human verification recorded")

    return {"manifest_hash": actual_hash, "images": len(entries), "problems": problems,
            "unique_files": len(hashes)}


def expected_requests(images: int, models: int, *, two_pass: bool,
                      tiles_per_image: int = 1) -> dict:
    passes = 2 if two_pass else 1
    per_model = images * tiles_per_image * passes
    return {"tiles_per_image": tiles_per_image, "passes_per_image": passes,
            "requests_per_model": per_model, "models": models,
            "total_requests": per_model * models}


class CountingProvider:
    """Wraps a provider and counts every call it actually makes."""

    def __init__(self, inner, name: str):
        self.inner = inner
        self.name = name
        self.calls = {"analysis": 0, "verify": 0}

    def bind_truth(self, objects):
        if hasattr(self.inner, "bind_truth"):
            self.inner.bind_truth(objects)

    @property
    def missed_ids(self):
        return getattr(self.inner, "missed_ids", set())

    def detect(self, tile, *, pass_name="analysis", geometry=None):
        self.calls[pass_name] = self.calls.get(pass_name, 0) + 1
        return self.inner.detect(tile, pass_name=pass_name, geometry=geometry)


def blind_subset(manifest_path: Path, count: int = BLIND_REVIEW_SUBSET) -> list[str]:
    """A reproducible random sample for independent second review.

    Seeded from the manifest's own hash, so the same frozen set always yields
    the same sample and nobody has to be trusted to have drawn it fairly --
    including me.
    """
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    ids = sorted(e["image_id"] for e in raw.get("images", []))
    chooser = random.Random(manifest_hash(manifest_path))
    return sorted(chooser.sample(ids, min(count, len(ids))))


def run(manifest_path: Path, out_root: Path, *, simulate: bool,
        budget_approval: str | None, expect_hash: str | None,
        budget_usd: float, require_verified: bool) -> int:
    scope = check_scope(manifest_path, expect_hash=expect_hash,
                        require_verified=require_verified and not simulate)
    print(f"manifest : {manifest_path}")
    print(f"sha256   : {scope['manifest_hash']}")
    print(f"images   : {scope['images']} ({scope['unique_files']} unique files)")
    if scope["problems"]:
        print("\nREFUSED -- the run does not match the approved scope:")
        for problem in scope["problems"]:
            print(f"  - {problem}")
        return 2

    images = dataset.load(manifest_path, split=PILOT_SPLIT)
    if len(images) != PILOT_IMAGES:
        print(f"REFUSED: {len(images)} dev images loaded, expected {PILOT_IMAGES}")
        return 2

    settings = PipelineSettings(strategy=PILOT_STRATEGY, two_pass=PILOT_TWO_PASS,
                                redaction=RedactionSettings())
    from benchmark.harness import strategies as strategy_module
    from PIL import Image as PILImage
    tiles = len(strategy_module.prepare(
        PILImage.new("RGB", (images[0].width, images[0].height)), PILOT_STRATEGY))
    expected = expected_requests(len(images), len(PILOT_MODELS),
                                 two_pass=PILOT_TWO_PASS, tiles_per_image=tiles)
    print(f"\nexpected requests: {expected['requests_per_model']} per model "
          f"x {expected['models']} models = {expected['total_requests']}")
    print(f"  ({len(images)} images x {tiles} tile x {expected['passes_per_image']} passes)")

    out_root.mkdir(parents=True, exist_ok=True)
    ledger_path = out_root / "ledger.json"
    if simulate:
        ledger = NullLedger()
    else:
        ledger = BudgetLedger(ledger_path, max_usd=budget_usd, run_id="pilot")
        print(f"\nbudget: ${ledger.spent_usd:.4f} spent of ${ledger.max_usd:.2f}")

    stopped: list[str] = []
    actual = {}
    for model in PILOT_MODELS:
        model_out = out_root / model.replace("/", "_")
        model_out.mkdir(parents=True, exist_ok=True)
        store = ResultStore(model_out / "results.jsonl")
        counters = []

        if simulate:
            from benchmark.harness.providers.fake import Pass2Provider, ScriptedProvider
            simulated_name = f"simulated-{model}"

            def factory(name=simulated_name, bucket=counters):
                provider = CountingProvider(ScriptedProvider(name), name)
                bucket.append(provider)
                return provider

            def pass2(provider, bucket=counters):
                inner = Pass2Provider(provider.inner, correlation=0.85)
                wrapper = CountingProvider(inner, inner.name)
                bucket.append(wrapper)
                return wrapper

            run_name = simulated_name
        else:
            from benchmark.harness.providers.gemini import GeminiProvider

            def factory(model=model, bucket=counters):
                provider = CountingProvider(
                    GeminiProvider(model, budget_approval=budget_approval), model)
                bucket.append(provider)
                return provider

            def pass2(provider):
                return provider

            run_name = model

        print(f"\n--- {run_name} -> {model_out} ---")
        if store.completed:
            print(f"    resuming: {len(store.completed)} image(s) already scored, "
                  "and not charged again")

        results = run_matrix(
            images, factory, strategies=[PILOT_STRATEGY], settings=settings,
            pass2_factory=pass2, model_name=run_name, ledger=ledger, store=store,
            on_stop=lambda stop, strategy, image_id: stopped.append(
                f"{run_name}/{strategy} at {image_id}: {stop}"))

        calls = {"analysis": sum(c.calls.get("analysis", 0) for c in counters),
                 "verify": sum(c.calls.get("verify", 0) for c in counters)}
        actual[run_name] = calls
        print(f"    requests: {calls['analysis']} analysis + {calls['verify']} verify "
              f"= {calls['analysis'] + calls['verify']}")

        # The partial report is written whether or not the run completed: it is
        # what the spend actually bought.
        summary = dataset.describe(images)
        (model_out / "report.md").write_text(
            report.render(summary, {run_name: results},
                          budget=None if simulate else ledger.summary()),
            encoding="utf-8")
        report.write_json(model_out / "results.json", summary, {run_name: results})
        if stopped:
            break

    print("\n=== requests: expected vs actual ===")
    total_actual = 0
    for name, calls in actual.items():
        got = calls["analysis"] + calls["verify"]
        total_actual += got
        mark = "ok" if got == expected["requests_per_model"] else "MISMATCH"
        print(f"  {name:<36} expected {expected['requests_per_model']:>4}  "
              f"actual {got:>4}  {mark}")
    print(f"  {'TOTAL':<36} expected {expected['total_requests']:>4}  "
          f"actual {total_actual:>4}")

    if stopped:
        print("\nstopped by the budget ceiling:")
        for line in stopped:
            print(f"  - {line}")
        print("Partial reports were written. Re-run the same command to resume; "
              "completed images are not charged again.")

    if not simulate:
        print(f"\nspend: {json.dumps(ledger.summary(), indent=2)}")

    print(f"\nblind second-review subset ({BLIND_REVIEW_SUBSET} images, seeded from the "
          f"manifest hash):\n  {', '.join(blind_subset(manifest_path))}")
    return 1 if stopped else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path,
                        default=Path("benchmark/datasets/pilot/manifest.json"))
    parser.add_argument("--out", type=Path, default=Path("benchmark/runs/pilot"))
    parser.add_argument("--simulate", action="store_true",
                        help="offline providers; no network, no spend")
    parser.add_argument("--execute", action="store_true",
                        help="make real, billable requests")
    parser.add_argument("--budget-approved", default=None,
                        help="YYYY-MM-DD:<approver>; required with --execute")
    parser.add_argument("--expect-hash", default=None,
                        help="refuse to run unless the manifest has this SHA-256")
    parser.add_argument("--budget", type=float, default=PILOT_BUDGET_USD)
    parser.add_argument("--no-verification-required", action="store_true",
                        help="allow images without recorded human verification "
                             "(simulation only)")
    parser.add_argument("--estimate", action="store_true", help="print the cost estimate")
    parser.add_argument("--blind-subset", action="store_true",
                        help="print the reproducible second-review sample and exit")
    arguments = parser.parse_args(argv)

    if arguments.blind_subset:
        print("\n".join(blind_subset(arguments.manifest)))
        return 0

    if arguments.estimate:
        estimate = estimate_run(images=PILOT_IMAGES, models=PILOT_MODELS,
                                strategies=[PILOT_STRATEGY], two_pass=PILOT_TWO_PASS,
                                contingency=0.0)
        print(json.dumps(estimate, indent=2))
        return 0

    if arguments.execute == arguments.simulate:
        print("choose exactly one of --simulate or --execute")
        return 2
    if arguments.execute and not arguments.budget_approved:
        print("--execute requires --budget-approved YYYY-MM-DD:<approver>. "
              "Paid execution is not authorised without it.")
        return 2
    if arguments.execute and arguments.no_verification_required:
        print("--no-verification-required is for simulation only: a paid run must "
              "use human-verified ground truth.")
        return 2

    try:
        return run(arguments.manifest, arguments.out, simulate=arguments.simulate,
                   budget_approval=arguments.budget_approved,
                   expect_hash=arguments.expect_hash, budget_usd=arguments.budget,
                   require_verified=not arguments.no_verification_required)
    except BudgetExceeded as stop:
        print(f"budget: {stop}")
        return 1
    except (ScopeError, dataset.DatasetError) as problem:
        print(f"refused: {problem}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
