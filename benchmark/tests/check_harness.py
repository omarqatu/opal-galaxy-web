"""Self-tests for the measuring instrument.

A benchmark that can only report success is worth nothing, so most of these
tests force a failure and assert that it is counted. They run offline, in
about a second, and need no API key:

    python -m benchmark.tests.check_harness
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness import dataset, redact, strategies  # noqa: E402
from benchmark.harness.guards import AuthorisationError, assert_not_client_material, \
    assert_paid_execution_approved  # noqa: E402
from benchmark.harness.metrics import coverage_by_mask, pass2_independence, summarise, \
    size_class, wilson  # noqa: E402
from benchmark.harness.providers.fake import Pass2Provider, ScriptedProvider  # noqa: E402
from benchmark.harness.providers.gemini import boxes_to_pixels  # noqa: E402
from benchmark.harness.runner import RunSettings, run_image  # noqa: E402
from benchmark.tools.make_fixtures import build  # noqa: E402

FAILURES: list[str] = []


def check(condition, label):
    if condition:
        print(f"  pass  {label}")
    else:
        print(f"  FAIL  {label}")
        FAILURES.append(label)


# ---------------------------------------------------------------- guards
def test_guards():
    print("guards")
    repo = Path(__file__).resolve().parents[2]
    try:
        assert_not_client_material(repo / "seed" / "images" / "gal-1.jpg")
        check(False, "repository client photographs are refused")
    except AuthorisationError:
        check(True, "repository client photographs are refused")

    try:
        assert_paid_execution_approved("gemini:any", None)
        check(False, "a billing provider is refused without budget approval")
    except AuthorisationError:
        check(True, "a billing provider is refused without budget approval")

    check(assert_paid_execution_approved("gemini:any", "2026-12-23:omar") == "2026-12-23:omar",
          "an approved token is accepted")


# ---------------------------------------------------------------- geometry
def test_coordinate_conversion():
    print("coordinates")
    # Google returns [ymin, xmin, ymax, xmax] on 0-1000. y comes first.
    pixels = boxes_to_pixels([100, 200, 300, 400], 1000, 500)
    check(pixels == (200.0, 50.0, 400.0, 150.0),
          f"0-1000 y-first maps to pixels x-first (got {pixels})")

    reversed_box = boxes_to_pixels([300, 400, 100, 200], 1000, 500)
    check(reversed_box == (200.0, 50.0, 400.0, 150.0), "inverted corners are normalised")


def test_token_estimate_matches_google_example():
    print("token model")
    # Google's worked example: 960x540 -> crop unit 360 -> 3 x 2 = 6 tiles.
    check(strategies.estimate_image_tokens(960, 540) == 6 * 258,
          "960x540 estimates as six tiles, per Google's documented example")
    check(strategies.estimate_image_tokens(200, 200) == 258,
          "an image under 384px costs one tile")
    small = strategies.estimate_strategy_tokens(4000, 3000, "edge1536")
    large = strategies.estimate_strategy_tokens(4000, 3000, "edge3072")
    tiled = strategies.estimate_strategy_tokens(4000, 3000, "tiles4")
    check(small == large,
          f"tiling is scale-invariant: edge1536 ({small}) == edge3072 ({large}) tokens")
    check(tiled > small, f"four tiles cost more than one image ({tiled} > {small})")


def test_strategy_roundtrip():
    print("strategies")
    image = Image.new("RGB", (2400, 1800))
    for name in ("edge1536", "edge3072", "tiles4"):
        tiles = strategies.prepare(image, name)
        # A box in the middle of each tile must map back inside the original.
        for tile in tiles:
            width, height = tile.image.size
            mapped = tile.to_original((width * 0.4, height * 0.4, width * 0.6, height * 0.6))
            inside = (0 <= mapped[0] < mapped[2] <= 2400) and (0 <= mapped[1] < mapped[3] <= 1800)
            if not inside:
                check(False, f"{name}: tile coordinates map back inside the original")
                return
    check(True, "every strategy maps tile coordinates back inside the original")

    tiles = strategies.prepare(image, "tiles4")
    check(len(tiles) == 4, "tiles4 produces four tiles")
    check(tiles[3].offset_x > 0 and tiles[3].offset_y > 0, "quadrant offsets are recorded")


# ---------------------------------------------------------------- redaction
def test_redaction_preserves_everything_else():
    print("redaction")
    rng = np.random.default_rng(1)
    noise = rng.integers(0, 255, (400, 600, 3), dtype=np.uint8)
    image = Image.fromarray(noise, "RGB")
    out, mask, expanded = redact.apply(image, [(100.0, 100.0, 160.0, 160.0)])
    changed = redact.pixels_changed_outside(image, out, mask)
    check(changed == 0, f"no pixel changes outside the mask (got {changed})")
    check(np.any(np.asarray(out)[100:160, 100:160] != noise[100:160, 100:160]),
          "pixels inside the box really changed")
    check(expanded[0][0] < 100 and expanded[0][2] > 160, "the safety margin widened the box")

    # A defect must be caught: paint one pixel outside the mask by hand.
    tampered = out.copy()
    tampered.putpixel((5, 5), (0, 0, 0))
    check(redact.pixels_changed_outside(image, tampered, mask) > 0,
          "a stray pixel outside the mask IS reported (negative control)")


def test_redaction_clips_at_edges():
    print("redaction edges")
    image = Image.new("RGB", (200, 200), (255, 255, 255))
    out, mask, _ = redact.apply(image, [(-50.0, -50.0, 30.0, 30.0), (180.0, 180.0, 260.0, 260.0)])
    check(redact.pixels_changed_outside(image, out, mask) == 0,
          "boxes crossing the frame edge are clipped without error")
    check(mask[0, 0] and mask[199, 199], "clipped boxes still cover the corners")


def test_exif_orientation():
    print("exif orientation")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        image = Image.new("RGB", (400, 200), (10, 20, 30))
        image.paste(Image.new("RGB", (40, 40), (250, 0, 0)), (0, 0))   # marker top-left
        exif = image.getexif()
        exif[0x0112] = 6
        image.rotate(90, expand=True).save(folder / "rotated.jpg", quality=98, exif=exif)
        loaded = redact.load_oriented(folder / "rotated.jpg")
        check(loaded.size == (400, 200),
              f"exif_transpose restores the displayed size (got {loaded.size})")
        corner = loaded.getpixel((5, 5))
        check(corner[0] > 180 and corner[1] < 90,
              f"the marker is back at the top-left after orientation (got {corner})")
        check("exif" not in loaded.info, "metadata is dropped on load")


def test_recompression_is_reported_separately():
    print("recompression")
    rng = np.random.default_rng(2)
    image = Image.fromarray(rng.integers(0, 255, (256, 256, 3), dtype=np.uint8), "RGB")
    delta = redact.recompression_delta(image, "WEBP", 82)
    check(delta["pixels_changed"] > 0,
          "lossy encoding does change pixels everywhere, which is why preservation "
          "is measured before it")


# ---------------------------------------------------------------- metrics
def test_metrics():
    print("metrics")
    mask = np.zeros((100, 100), dtype=bool)
    mask[10:30, 10:30] = True
    check(coverage_by_mask((10.0, 10.0, 30.0, 30.0), mask) == 1.0, "full coverage reads as 1.0")
    check(abs(coverage_by_mask((10.0, 10.0, 50.0, 30.0), mask) - 0.5) < 0.01,
          "half coverage reads as ~0.5")
    check(coverage_by_mask((60.0, 60.0, 80.0, 80.0), mask) == 0.0, "no coverage reads as 0.0")

    low, high = wilson(0, 40)
    check(low == 0.0 and 0.05 < high < 0.12,
          f"zero failures in 40 gives a real upper bound, not 0% (got {high:.3f})")
    check(size_class((0.0, 0.0, 10.0, 20.0), 1000) == "small", "2% of frame height is small")
    check(size_class((0.0, 0.0, 10.0, 50.0), 1000) == "medium", "5% is medium")
    check(size_class((0.0, 0.0, 10.0, 200.0), 1000) == "large", "20% is large")


# ---------------------------------------------------------------- end to end
def _fixture_images(folder: Path):
    manifest = build(folder, count=12)
    return dataset.load(manifest)


def test_leaks_are_reported():
    """The decisive test: when detection fails and nothing flags the image,
    the harness must count a leak. Manual-review routing is switched off so
    that the failure cannot be absorbed by a flag."""
    print("leak reporting (negative control)")
    with tempfile.TemporaryDirectory() as temporary:
        images = _fixture_images(Path(temporary))
        blind = ScriptedProvider("blind", miss_rates={"small": 1.0, "medium": 1.0, "large": 1.0})
        settings = RunSettings(strategy="edge1536", two_pass=False,
                               flag_on_uncertain=False, small_face_fraction=0.0,
                               max_detections=10_000, min_pixels=0,
                               min_confidence=0.0, flag_person_without_face=False,
                               flag_on_malformed=False)
        outcomes = [run_image(i, blind, settings, model_name="blind") for i in images]
        stats = summarise(outcomes)
        leaked = sum(row["leaked"] for row in stats["per_object"])
        check(leaked > 0, f"a detector that sees nothing produces leaks (got {leaked})")
        check(stats["per_image"]["images_with_a_leak"] > 0, "leaking images are counted")
        check(stats["per_image"]["leak_rate"] == 1.0,
              f"every image with an object leaks (got {stats['per_image']['leak_rate']})")
        check(stats["pixel_preservation"]["total_pixels_changed_outside"] == 0,
              "a detector that finds nothing changes no pixels at all")

        perfect = ScriptedProvider("perfect", miss_rates={"small": 0.0, "medium": 0.0,
                                                          "large": 0.0}, jitter_px=0.0)
        outcomes = [run_image(i, perfect, settings, model_name="perfect") for i in images]
        stats = summarise(outcomes)
        leaked = sum(row["leaked"] for row in stats["per_object"])
        check(leaked == 0, f"a perfect detector produces no leaks (got {leaked})")
        check(stats["pixel_preservation"]["clean_images_touched"] == 0,
              "clean control images are never touched")


def test_manual_review_absorbs_failures_separately():
    """An uncovered object inside a flagged image is reported under its own
    heading, never folded into the leak count and never hidden.

    The flag here comes from a runtime signal -- the detector saying it was
    unsure -- because that is the only kind of signal production will have.
    An earlier version of this test flagged images by looking at the annotated
    face size, which is exactly the leak the isolation work removed.
    """
    print("manual review accounting")
    with tempfile.TemporaryDirectory() as temporary:
        images = _fixture_images(Path(temporary))
        unsure = ScriptedProvider("unsure", miss_rates={"small": 1.0, "medium": 1.0,
                                                        "large": 1.0},
                                  uncertain_rate=1.0)
        settings = RunSettings(strategy="edge1536", two_pass=False)
        outcomes = [run_image(i, unsure, settings, model_name="unsure") for i in images]
        stats = summarise(outcomes)
        check(all(o.flagged_manual for o in outcomes),
              "a detector reporting uncertainty flags every image")
        check(sum(row["leaked"] for row in stats["per_object"]) == 0,
              "a flagged image is not counted as a leak")
        check(sum(row["saved_by_flag"] for row in stats["per_object"]) > 0,
              "uncovered objects in flagged images are counted separately, not hidden")
        check("detector reported uncertainty" in stats["manual_review"]["reasons"],
              f"the report says which rule flagged them "
              f"({list(stats['manual_review']['reasons'])})")


def test_pass2_independence_measurement():
    print("second-pass independence")
    with tempfile.TemporaryDirectory() as temporary:
        images = _fixture_images(Path(temporary))
        settings = RunSettings(strategy="edge1536", two_pass=True,
                               small_face_fraction=0.0, flag_on_uncertain=False,
                               min_confidence=0.0, flag_person_without_face=False,
                               flag_on_malformed=False, flag_on_pass2_detection=False)

        provider = ScriptedProvider("p", miss_rates={"small": 1.0, "medium": 0.0, "large": 0.0})
        correlated = Pass2Provider(provider, correlation=1.0)
        outcomes = [run_image(i, provider, settings, pass2_provider=correlated, model_name="p")
                    for i in images]
        fully_correlated = pass2_independence(outcomes)
        check(fully_correlated["conditional_recovery_rate"] == 0.0,
              "a perfectly correlated second pass recovers nothing, and is reported as such")

        provider = ScriptedProvider("p", miss_rates={"small": 1.0, "medium": 0.0, "large": 0.0})
        independent = Pass2Provider(provider, correlation=0.0)
        outcomes = [run_image(i, provider, settings, pass2_provider=independent, model_name="p")
                    for i in images]
        uncorrelated = pass2_independence(outcomes)
        check(uncorrelated["conditional_recovery_rate"] == 1.0,
              "a fully independent second pass recovers everything, and is reported as such")
        check(fully_correlated["objects_missed_by_pass1"] > 0,
              "the measurement had missed objects to work with")


def test_dataset_rejects_bad_ground_truth():
    print("dataset validation")
    import json
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = build(folder, count=4)
        manifest = json.loads(manifest_path.read_text())
        manifest["images"][0]["objects"] = [{"kind": "face", "box": [0, 0, 99999, 99999]}]
        manifest_path.write_text(json.dumps(manifest))
        try:
            dataset.load(manifest_path)
            check(False, "a box outside the oriented image is refused")
        except dataset.DatasetError:
            check(True, "a box outside the oriented image is refused")

        manifest["images"][0]["objects"] = []
        manifest["images"][0]["client_photograph"] = True
        manifest_path.write_text(json.dumps(manifest))
        try:
            dataset.load(manifest_path)
            check(False, "a client photograph is refused while approval is pending")
        except AuthorisationError:
            check(True, "a client photograph is refused while approval is pending")


def main() -> int:
    for test in (test_guards, test_coordinate_conversion, test_token_estimate_matches_google_example,
                 test_strategy_roundtrip, test_redaction_preserves_everything_else,
                 test_redaction_clips_at_edges, test_exif_orientation,
                 test_recompression_is_reported_separately, test_metrics,
                 test_leaks_are_reported, test_manual_review_absorbs_failures_separately,
                 test_pass2_independence_measurement, test_dataset_rejects_bad_ground_truth):
        test()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("all harness self-tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
