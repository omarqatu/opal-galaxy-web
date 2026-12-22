"""Regression tests for the second review: strict validation, pilot scope,
resumability and dataset splits.

    python -m benchmark.tests.check_pilot

Each group names the defect it guards. The first reproduces the exact response
that was reported as wrongly accepted.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness import dataset, pipeline  # noqa: E402
from benchmark.harness.ledger import BudgetExceeded, BudgetLedger  # noqa: E402
from benchmark.harness.pipeline import PipelineSettings  # noqa: E402
from benchmark.harness.providers.base import ProviderResult  # noqa: E402
from benchmark.harness.providers.gemini import parse_payload  # noqa: E402
from benchmark.harness.runner import evaluate_image, run_matrix  # noqa: E402
from benchmark.harness.budget import register_offline_model  # noqa: E402
from benchmark.harness.store import ResultStore  # noqa: E402
from benchmark.tools import pilot as pilot_tool  # noqa: E402
from benchmark.tools.make_pilot_set import build as build_pilot  # noqa: E402

FAILURES: list[str] = []


def check(condition, label):
    if condition:
        print(f"  pass  {label}")
    else:
        print(f"  FAIL  {label}")
        FAILURES.append(label)


COMPLETE = {"detections": [], "people_present": False, "uncertain": False}


# ===================================================================== issue 1
def test_the_exact_reported_response_is_rejected():
    """DEFECT, as reported: {"detections": []} was accepted as a valid clean
    response although people_present and uncertain were absent."""
    print("issue 1: the exact reported response")
    result = parse_payload({"detections": []}, 1000, 800)
    check(result.malformed_response,
          '{"detections": []} is rejected as malformed')
    check(result.people_present is None and result.uncertain is None,
          "its safety fields read as unknown, not False")
    check("people_present" in result.malformed_reason
          and "uncertain" in result.malformed_reason,
          f"the reason names both absent fields ({result.malformed_reason[:60]}…)")

    check(not parse_payload(COMPLETE, 1000, 800).malformed_response,
          "a complete response with no detections is still accepted")


def test_every_missing_or_mistyped_required_field_is_rejected():
    print("issue 1: required fields")
    cases = {
        "people_present absent": {"detections": [], "uncertain": False},
        "uncertain absent": {"detections": [], "people_present": False},
        "detections absent": {"people_present": False, "uncertain": False},
        "empty object": {},
        "people_present is a string": {"detections": [], "people_present": "no",
                                       "uncertain": False},
        "uncertain is an integer": {"detections": [], "people_present": False,
                                    "uncertain": 0},
        "detections is an object": {"detections": {}, "people_present": False,
                                    "uncertain": False},
        "response is a list": [],
        "response is a string": "no faces found",
        "response is null": None,
    }
    for label, payload in cases.items():
        result = parse_payload(payload, 1000, 800)
        if not (result.malformed_response and result.people_present is None
                and result.uncertain is None):
            check(False, f"{label} is rejected with unknown safety fields")
            continue
        check(True, f"{label} is rejected with unknown safety fields")


def test_malformed_detection_entries_are_counted():
    print("issue 1: detection entries")
    def with_entries(*entries):
        return parse_payload({"detections": list(entries), "people_present": False,
                              "uncertain": False}, 1000, 800)

    good = {"kind": "face", "box_2d": [100, 100, 300, 300], "confidence": 0.9}
    cases = {
        "box out of the 0-1000 range": {"kind": "face", "box_2d": [0, 0, 1600, 500],
                                        "confidence": 0.9},
        "negative coordinate": {"kind": "face", "box_2d": [-10, 0, 100, 100],
                                "confidence": 0.9},
        "three coordinates": {"kind": "face", "box_2d": [1, 2, 3], "confidence": 0.9},
        "non-numeric coordinate": {"kind": "face", "box_2d": ["a", 2, 3, 4],
                                   "confidence": 0.9},
        "zero area": {"kind": "face", "box_2d": [100, 100, 100, 300], "confidence": 0.9},
        "unknown kind": {"kind": "teapot", "box_2d": [10, 10, 50, 50], "confidence": 0.9},
        "kind missing": {"box_2d": [10, 10, 50, 50], "confidence": 0.9},
        "confidence missing": {"kind": "face", "box_2d": [10, 10, 50, 50]},
        "confidence above 1": {"kind": "face", "box_2d": [10, 10, 50, 50],
                               "confidence": 1.4},
        "entry is a string": "face at the top left",
    }
    for label, entry in cases.items():
        result = with_entries(entry)
        check(result.malformed == 1 and not result.detections,
              f"{label} is counted as malformed, not used")

    mixed = with_entries(good, {"kind": "face", "box_2d": [0, 0, 1600, 5], "confidence": 0.9})
    check(len(mixed.detections) == 1 and mixed.malformed == 1,
          "one bad entry does not discard the good ones beside it")


def test_unknown_safety_fields_force_manual_review():
    print("issue 1: unknown fields reach the decision")
    image = Image.new("RGB", (2000, 1500), (90, 100, 110))
    settings = PipelineSettings(strategy="edge1536", two_pass=False)
    for name in ("silent", "malformed", "good"):
        register_offline_model(name)

    class Silent:
        name, bills = "silent", False
        def detect(self, tile, *, pass_name="analysis", geometry=None):
            return ProviderResult(detections=[])      # says nothing either way

    result = pipeline.analyse(image, Silent(), settings, model_name="silent")
    check(result.needs_manual_review,
          f"a provider that states neither field flags the image "
          f"({result.review_reasons})")

    class Malformed:
        name, bills = "malformed", False
        def detect(self, tile, *, pass_name="analysis", geometry=None):
            return parse_payload({"detections": []}, *tile.size)

    result = pipeline.analyse(image, Malformed(), settings, model_name="malformed")
    check(result.needs_manual_review,
          "the exact reported response flags the image end to end")

    # And on the second pass, where it was equally possible.
    class Good:
        name, bills = "good", False
        def detect(self, tile, *, pass_name="analysis", geometry=None):
            return ProviderResult(detections=[], people_present=False, uncertain=False)

    two_pass = PipelineSettings(strategy="edge1536", two_pass=True)
    result = pipeline.analyse(image, Good(), two_pass, pass2_provider=Malformed(),
                              model_name="good")
    check(result.needs_manual_review,
          "a malformed verification response flags the image too")


# ===================================================================== issue 2
def _pilot_set(folder: Path, count: int = 40):
    return build_pilot(folder, count=count)


def test_pilot_scope_is_enforced():
    print("issue 2: pilot scope")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder)
        scope = pilot_tool.check_scope(manifest_path, require_verified=False)
        check(not scope["problems"], f"a correct 40-image set passes ({scope['problems'][:2]})")
        check(scope["images"] == 40 and scope["unique_files"] == 40,
              "40 images, all byte-distinct")

        raw = json.loads(manifest_path.read_text())

        trimmed = dict(raw, images=raw["images"][:39])
        path = folder / "trimmed.json"
        path.write_text(json.dumps(trimmed))
        check(any("39 images" in p for p in pilot_tool.check_scope(
            path, require_verified=False)["problems"]),
            "39 images is refused")

        heldout = json.loads(json.dumps(raw))
        heldout["images"][3]["split"] = "heldout"
        path = folder / "heldout.json"
        path.write_text(json.dumps(heldout))
        problems = pilot_tool.check_scope(path, require_verified=False)["problems"]
        check(any("held-out" in p for p in problems),
              "a held-out image in the pilot manifest is refused")

        duplicated = json.loads(json.dumps(raw))
        duplicated["images"][5]["file"] = duplicated["images"][4]["file"]
        duplicated["images"][5]["sha256"] = duplicated["images"][4]["sha256"]
        path = folder / "dup.json"
        path.write_text(json.dumps(duplicated))
        check(any("identical" in p for p in pilot_tool.check_scope(
            path, require_verified=False)["problems"]),
            "a duplicated image is refused")

        check(any("does not match the frozen" in p for p in pilot_tool.check_scope(
            manifest_path, expect_hash="0" * 64, require_verified=False)["problems"]),
            "a manifest whose hash does not match the frozen one is refused")

        check(any("human verification" in p for p in pilot_tool.check_scope(
            manifest_path, require_verified=True)["problems"]),
            "unverified ground truth is refused when verification is required")

        unconfirmed = json.loads(json.dumps(raw))
        del unconfirmed["images"][2]["client_photograph"]
        path = folder / "unconfirmed.json"
        path.write_text(json.dumps(unconfirmed))
        check(any("client_photograph" in p for p in pilot_tool.check_scope(
            path, require_verified=False)["problems"]),
            "an image without an explicit non-client confirmation is refused")


def test_expected_request_count():
    print("issue 2: request counting")
    expected = pilot_tool.expected_requests(40, 3, two_pass=True, tiles_per_image=1)
    check(expected["requests_per_model"] == 80, "80 requests per model (40 x 1 tile x 2 passes)")
    check(expected["total_requests"] == 240, "240 requests across three models")
    single = pilot_tool.expected_requests(40, 3, two_pass=False, tiles_per_image=1)
    check(single["total_requests"] == 120, "one pass halves it")


def test_blind_subset_is_reproducible_and_from_the_set():
    print("issue 2: blind review subset")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder)
        first = pilot_tool.blind_subset(manifest_path)
        second = pilot_tool.blind_subset(manifest_path)
        check(first == second, f"the same manifest always yields the same sample ({first[:3]}…)")
        check(len(first) == 8 and len(set(first)) == 8, "eight distinct images")
        ids = {e["image_id"] for e in json.loads(manifest_path.read_text())["images"]}
        check(set(first) <= ids, "every sampled id is in the set")

        # A different set must give a different sample, or the draw is not tied
        # to the set at all. The seed is varied, because the generator is
        # deterministic: rebuilding with the same seed produces byte-identical
        # files, and the same sample from them is the reproducibility property,
        # not a bug.
        other = build_pilot(Path(temporary) / "other", count=40, seed=99)
        check(pilot_tool.blind_subset(other) != first,
              "a genuinely different manifest yields a different sample")


def test_dry_run_matches_expected_requests():
    print("issue 2: offline dry run")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=40)
        out = folder / "runs"
        code = pilot_tool.run(manifest_path, out, simulate=True, budget_approval=None,
                              expect_hash=None, budget_usd=2.0, require_verified=False)
        check(code == 0, "the simulated pilot completes")
        for model in pilot_tool.PILOT_MODELS:
            results = out / model / "results.jsonl"
            check(results.exists() and len(results.read_text().splitlines()) == 40,
                  f"{model}: 40 results persisted incrementally")
            check((out / model / "report.md").exists(), f"{model}: a report was written")


# ===================================================================== issue 3
def test_resume_does_not_rebill_completed_work():
    print("issue 3: resume without rebilling")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=6)
        images = dataset.load(manifest_path, split="dev")
        store_path = folder / "results.jsonl"

        class Billing:
            name, bills = "gemini-helium", True
            def __init__(self):
                self.calls = 0
            def detect(self, tile, *, pass_name="analysis", geometry=None):
                self.calls += 1
                return ProviderResult(detections=[], people_present=False, uncertain=False,
                                      tokens_in=20_000, tokens_out=500)

        settings = PipelineSettings(strategy="edge1536", two_pass=False)
        first_provider = Billing()
        ledger = BudgetLedger(folder / "ledger.json", max_usd=0.12, run_id="r")
        store = ResultStore(store_path)
        stopped = []
        run_matrix(images, lambda: first_provider, strategies=["edge1536"],
                   settings=settings, model_name="gemini-helium", ledger=ledger,
                   store=store, on_stop=lambda s, st, i: stopped.append(i))
        done_first = len(store.completed)
        spent_first = ledger.spent_usd
        calls_first = first_provider.calls
        check(stopped and done_first > 0,
              f"the run stopped at the ceiling after {done_first} image(s)")
        check(store_path.exists() and len(store_path.read_text().splitlines()) == done_first,
              "completed results are on disk, not only in memory")

        # Resume with a fresh provider and the same ledger and store.
        second_provider = Billing()
        ledger2 = BudgetLedger(folder / "ledger.json", max_usd=0.12, run_id="r")
        store2 = ResultStore(store_path)
        check(len(store2.completed) == done_first,
              "the resumed run sees the completed images")
        check(abs(ledger2.spent_usd - spent_first) < 1e-9,
              f"and the spend already incurred (${spent_first:.4f})")
        run_matrix(images, lambda: second_provider, strategies=["edge1536"],
                   settings=settings, model_name="gemini-helium", ledger=ledger2,
                   store=store2, on_stop=lambda s, st, i: None)
        check(second_provider.calls == 0,
              f"no request was made for already-completed work "
              f"(first run made {calls_first}, resume made {second_provider.calls})")
        check(abs(ledger2.spent_usd - spent_first) < 1e-9,
              "and nothing further was charged")


def test_partial_results_survive_budget_exhaustion():
    print("issue 3: partial results preserved")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=6)
        images = dataset.load(manifest_path, split="dev")

        class Billing:
            name, bills = "gemini-helium", True
            def detect(self, tile, *, pass_name="analysis", geometry=None):
                return ProviderResult(detections=[], people_present=False, uncertain=False,
                                      tokens_in=20_000, tokens_out=500)

        ledger = BudgetLedger(folder / "l.json", max_usd=0.12)
        store = ResultStore(folder / "r.jsonl")
        results = run_matrix(images, Billing, strategies=["edge1536"],
                             settings=PipelineSettings(strategy="edge1536", two_pass=False),
                             model_name="gemini-helium", ledger=ledger, store=store,
                             on_stop=lambda s, st, i: None)
        completed = results["edge1536"]
        check(0 < len(completed) < len(images),
              f"a partial result set is returned, not an exception "
              f"({len(completed)} of {len(images)})")
        from benchmark.harness.metrics import summarise
        check(summarise(completed)["cost"]["images"] == len(completed),
              "it can still be summarised into a report")


def test_truncated_result_file_still_resumes():
    print("issue 3: a half-written line")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "r.jsonl"
        from benchmark.harness.metrics import ImageOutcome
        store = ResultStore(path)
        store.add(ImageOutcome(image_id="a", strategy="edge1536", model="m"))
        store.add(ImageOutcome(image_id="b", strategy="edge1536", model="m"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"image_id": "c", "strat')       # killed mid-write
        reopened = ResultStore(path)
        check(len(reopened.completed) == 2,
              "the two complete entries load")
        check(reopened.skipped_lines == 1, "the truncated line is dropped and reported")


def test_ceiling_is_never_raised_silently():
    print("issue 3: the ceiling cannot drift")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "l.json"
        ledger = BudgetLedger(path, max_usd=2.00)
        ledger.record("gemini-helium", tokens_in=100_000, tokens_out=1000,
                      fallback_tokens_in=0, fallback_tokens_out=0)
        try:
            BudgetLedger(path, max_usd=20.00)
            check(False, "reopening with a higher ceiling is refused")
        except BudgetExceeded:
            check(True, "reopening with a higher ceiling is refused")
        same = BudgetLedger(path, max_usd=2.00)
        check(abs(same.spent_usd - ledger.spent_usd) < 1e-9,
              "restating the original ceiling resumes normally")


# ===================================================================== issue 4
def test_split_is_preserved_through_loading():
    """DEFECT: EvaluationImage.split had a default and the loader never passed
    the manifest's value, so every image reported as dev -- held-out included."""
    print("issue 4: dataset splits")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=6)
        raw = json.loads(manifest_path.read_text())
        raw["images"][0]["split"] = "heldout"
        raw["images"][1]["split"] = "heldout"
        manifest_path.write_text(json.dumps(raw))

        every = dataset.load(manifest_path)
        described = dataset.describe(every)
        check(described["by_split"] == {"heldout": 2, "dev": 4},
              f"describe() reports the real splits (got {described['by_split']})")
        check([i.split for i in every].count("heldout") == 2,
              "the loaded records carry their split")
        check(len(dataset.load(manifest_path, split="dev")) == 4, "dev filter returns 4")
        check(len(dataset.load(manifest_path, split="heldout")) == 2,
              "held-out filter returns 2")

        import dataclasses
        field = {f.name: f for f in dataclasses.fields(dataset.EvaluationImage)}["split"]
        check(field.default is dataclasses.MISSING,
              "split has no default, so a loader that forgets it fails loudly")


def test_heldout_cannot_enter_a_pilot_run():
    print("issue 4: held-out data stays out of the pilot")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=40)
        raw = json.loads(manifest_path.read_text())
        raw["images"][7]["split"] = "heldout"
        manifest_path.write_text(json.dumps(raw))

        problems = pilot_tool.check_scope(manifest_path, require_verified=False)["problems"]
        check(any("held-out" in p for p in problems),
              "the scope check refuses a manifest containing held-out images")

        code = pilot_tool.run(manifest_path, folder / "runs", simulate=True,
                              budget_approval=None, expect_hash=None, budget_usd=2.0,
                              require_verified=False)
        check(code == 2, "and the pilot refuses to run at all")
        check(not (folder / "runs" / pilot_tool.PILOT_MODELS[0]).exists()
              or not list((folder / "runs" / pilot_tool.PILOT_MODELS[0]).glob("*.jsonl")),
              "no results were produced")

        check(all(i.split == "dev" for i in dataset.load(manifest_path, split="dev")),
              "and the dev filter never returns a held-out image")


def test_unrecognised_split_is_an_error():
    print("issue 4: an unrecognised split")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = _pilot_set(folder, count=4)
        raw = json.loads(manifest_path.read_text())
        raw["images"][0]["split"] = "hold-out"       # plausible, and wrong
        manifest_path.write_text(json.dumps(raw))
        try:
            dataset.load(manifest_path)
            check(False, "a misspelled split raises instead of silently becoming dev")
        except dataset.DatasetError:
            check(True, "a misspelled split raises instead of silently becoming dev")


def main() -> int:
    for test in (test_the_exact_reported_response_is_rejected,
                 test_every_missing_or_mistyped_required_field_is_rejected,
                 test_malformed_detection_entries_are_counted,
                 test_unknown_safety_fields_force_manual_review,
                 test_pilot_scope_is_enforced,
                 test_expected_request_count,
                 test_blind_subset_is_reproducible_and_from_the_set,
                 test_dry_run_matches_expected_requests,
                 test_resume_does_not_rebill_completed_work,
                 test_partial_results_survive_budget_exhaustion,
                 test_truncated_result_file_still_resumes,
                 test_ceiling_is_never_raised_silently,
                 test_split_is_preserved_through_loading,
                 test_heldout_cannot_enter_a_pilot_run,
                 test_unrecognised_split_is_an_error):
        test()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("all pilot / validation / resume regression tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
