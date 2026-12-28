"""Regression tests for ground-truth isolation, verification safety and spend control.

These exist because of three defects found in review. Each test below names the
defect it guards, so that a future change that reintroduces one fails here with
an explanation rather than a bare assertion.

    python -m benchmark.tests.check_isolation
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness import budget, dataset, pipeline, runner  # noqa: E402
from benchmark.harness.ledger import BudgetExceeded, BudgetLedger, NullLedger  # noqa: E402
from benchmark.harness.pipeline import PipelineSettings  # noqa: E402
from benchmark.harness.providers.base import Detection, ProviderResult, \
    validate_detection  # noqa: E402
from benchmark.harness.providers.fake import FixedProvider, Pass2Provider, \
    ScriptedProvider  # noqa: E402
from benchmark.harness.redact import RedactionSettings  # noqa: E402
from benchmark.tools.make_fixtures import build  # noqa: E402

FAILURES: list[str] = []


def check(condition, label):
    if condition:
        print(f"  pass  {label}")
    else:
        print(f"  FAIL  {label}")
        FAILURES.append(label)


def fixtures(folder: Path, count: int = 12):
    return dataset.load(build(folder, count=count))


# ===================================================================== issue 1
def test_pipeline_cannot_reach_ground_truth():
    """DEFECT: routing used image.objects, so a blind detector was rescued by
    the answer key. The pipeline must have no path to annotations at all."""
    print("issue 1: ground-truth isolation")

    import ast
    tree = ast.parse(Path(pipeline.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(f"{node.module or ''}.{a.name}" for a in node.names)
    check(not any("dataset" in name for name in imported),
          f"pipeline.py imports no dataset module (imports: {sorted(imported)})")
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    check("objects" not in attributes,
          "pipeline.py never reads an .objects attribute")

    import inspect
    parameters = set(inspect.signature(pipeline.analyse).parameters)
    forbidden = {"ground_truth", "truth", "objects", "annotations", "image_record"}
    check(not (parameters & forbidden),
          f"pipeline.analyse has no annotation parameter (has {sorted(parameters)})")


def test_blind_detector_leaks_under_production_defaults():
    """The decisive one. A detector that misses a small face must produce a
    measured leak unless an *independent runtime signal* flags the image."""
    print("issue 1: a blind detector leaks")
    with tempfile.TemporaryDirectory() as temporary:
        images = fixtures(Path(temporary))
        # Blind to small objects only: it still returns the large and medium
        # ones, so people_present and small-face runtime signals do not fire
        # on its behalf. Nothing but ground truth could rescue the small ones.
        blind = ScriptedProvider("blind", miss_rates={"small": 1.0, "medium": 0.0,
                                                      "large": 0.0}, jitter_px=0.0)
        settings = PipelineSettings(strategy="edge1536", two_pass=False)
        outcomes = [runner.evaluate_image(i, blind, settings, model_name="blind")
                    for i in images]

        small = [o for image in outcomes for o in image.objects if o.size == "small"]
        leaked = [image for image in outcomes if image.is_privacy_failure]
        check(len(small) > 0, f"the fixtures contain small objects to miss ({len(small)})")
        check(len(leaked) > 0,
              f"a detector blind to small objects produces measured leaks "
              f"({len(leaked)} images)")
        check(any(not o.redacted and not o.flagged_manual for o in small),
              "at least one small object leaked without being saved by a flag")


def test_ground_truth_cannot_change_routing():
    """Same pixels, same detector output, different answer key -> identical
    decision. If annotations can move a routing decision, the isolation is
    broken however the code is arranged."""
    print("issue 1: annotations change evaluation only")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        manifest_path = build(folder, count=6)
        original = json.loads(manifest_path.read_text())

        # A detector whose answer never depends on anything it is shown.
        fixed = [Detection("face", (100.0, 100.0, 200.0, 220.0), 0.9)]

        def decisions_for(manifest_dict) -> list[tuple]:
            path = folder / "variant.json"
            path.write_text(json.dumps(manifest_dict))
            images = dataset.load(path)
            provider = FixedProvider(fixed)
            settings = PipelineSettings(strategy="edge1536", two_pass=False)
            out = []
            for image in images:
                outcome = runner.evaluate_image(image, provider, settings, model_name="fixed")
                out.append((outcome.image_id, outcome.flagged_manual,
                            tuple(outcome.review_reasons), outcome.pixels_changed_outside))
            return out

        before = decisions_for(original)

        mutated = json.loads(manifest_path.read_text())
        for entry in mutated["images"]:
            # Move every annotation somewhere else entirely, and add one.
            for obj in entry["objects"]:
                obj["box"] = [10.0, 10.0, 60.0, 80.0]
                obj["size"] = "small"
            entry["objects"].append({"kind": "face", "box": [500.0, 500.0, 530.0, 540.0],
                                     "size": "small"})
        after = decisions_for(mutated)

        check(before == after,
              "routing decisions are byte-identical under two different answer keys")

        # And prove the evaluation DID notice the change, so the test above is
        # not passing merely because nothing happened.
        path = folder / "variant.json"
        path.write_text(json.dumps(mutated))
        provider = FixedProvider(fixed)
        settings = PipelineSettings(strategy="edge1536", two_pass=False)
        mutated_objects = sum(
            len(runner.evaluate_image(i, provider, settings, model_name="fixed").objects)
            for i in dataset.load(path))
        path.write_text(json.dumps(original))
        original_objects = sum(
            len(runner.evaluate_image(i, FixedProvider(fixed), settings,
                                      model_name="fixed").objects)
            for i in dataset.load(path))
        check(mutated_objects != original_objects,
              f"the evaluation layer did see the changed answer key "
              f"({original_objects} -> {mutated_objects} scored objects)")


def test_runtime_signals_still_flag():
    """Isolation must not have removed the real safety net: the runtime signals
    that production will genuinely have."""
    print("issue 1: runtime signals survive")
    image = Image.new("RGB", (2000, 1500), (90, 100, 110))
    settings = PipelineSettings(strategy="edge1536", two_pass=False)

    cases = {
        "detector uncertainty": FixedProvider([], uncertain=True),
        "a person with no face": FixedProvider([], people_present=True),
        "a tiny detected face": FixedProvider(
            [Detection("face", (100.0, 100.0, 118.0, 118.0), 0.9)]),
        "a low-confidence detection": FixedProvider(
            [Detection("face", (100.0, 100.0, 400.0, 500.0), 0.10)]),
        "a malformed detection": FixedProvider([], malformed=2),
        "an unparseable response": FixedProvider([], malformed_response=True),
        "a failed call": FixedProvider([], error="503 from provider"),
    }
    for label, provider in cases.items():
        result = pipeline.analyse(image, provider, settings, model_name="fixed")
        check(result.needs_manual_review, f"{label} routes the image to manual review")

    clear = FixedProvider([Detection("face", (100.0, 100.0, 400.0, 500.0), 0.95)])
    result = pipeline.analyse(image, clear, settings, model_name="fixed")
    check(not result.needs_manual_review,
          "a confident, well-sized, fully covered detection is cleared "
          f"(reasons: {result.review_reasons})")


# ===================================================================== issue 2
def test_verification_uncertainty_is_not_silence():
    """DEFECT: _verify ignored result.uncertain, so 'I am not sure' with no
    detections read as 'nothing found' and cleared the image."""
    print("issue 2: verification safety")
    image = Image.new("RGB", (2000, 1500), (90, 100, 110))
    settings = PipelineSettings(strategy="edge1536", two_pass=True)
    confident = FixedProvider([Detection("face", (100.0, 100.0, 400.0, 500.0), 0.95)])

    unsure_pass2 = FixedProvider([], uncertain=True, name="p2")
    result = pipeline.analyse(image, confident, settings, pass2_provider=unsure_pass2,
                              model_name="fixed")
    check(result.needs_manual_review,
          "pass 2 reporting uncertainty with no detections forces manual review")
    check(any("uncertain" in r for r in result.review_reasons),
          f"the reason names the uncertainty ({result.review_reasons})")

    for label, provider in {
        "a failed verification call": FixedProvider([], error="timeout", name="p2"),
        "an unparseable verification response": FixedProvider(
            [], malformed_response=True, name="p2"),
        "a malformed verification detection": FixedProvider([], malformed=1, name="p2"),
        "a residual found after redaction": FixedProvider(
            [Detection("licence_plate", (900.0, 900.0, 1100.0, 980.0), 0.8)], name="p2"),
    }.items():
        result = pipeline.analyse(image, confident, settings, pass2_provider=provider,
                                  model_name="fixed")
        check(result.needs_manual_review, f"{label} forces manual review")


def test_incomplete_coverage_of_a_detected_object_flags():
    """A detection the redaction did not actually cover is a defect, and must
    reach a human even though the model 'found' it."""
    print("issue 2: incomplete coverage")
    image = Image.new("RGB", (2000, 1500), (90, 100, 110))
    # Zero margin and a style that paints nothing is not available, so instead
    # place a detection mostly outside the frame: the painted mask can only
    # cover the visible part, and coverage is measured on the mask.
    settings = PipelineSettings(strategy="edge1536", two_pass=False,
                                redaction=RedactionSettings(margin=0.0, min_margin_px=0))
    partly_outside = FixedProvider(
        [Detection("face", (1900.0, 1400.0, 2400.0, 1900.0), 0.95)])
    result = pipeline.analyse(image, partly_outside, settings, model_name="fixed")
    check(result.needs_manual_review,
          f"a detection the mask could not fully cover flags ({result.review_reasons})")


def test_multiple_objects_of_one_kind_are_kept_apart():
    """DEFECT: the old verification keyed outcomes by kind, collapsing several
    faces into one. Three faces must score as three."""
    print("issue 2: several objects of one kind")
    image = Image.new("RGB", (2000, 1500), (90, 100, 110))
    settings = PipelineSettings(strategy="edge1536", two_pass=False)
    three = FixedProvider([
        Detection("face", (100.0, 100.0, 300.0, 340.0), 0.9),
        Detection("face", (800.0, 200.0, 1000.0, 440.0), 0.9),
        Detection("face", (1500.0, 900.0, 1700.0, 1140.0), 0.9)])
    result = pipeline.analyse(image, three, settings, model_name="fixed")
    check(len(result.detections) == 3,
          f"three separate faces stay three detections (got {len(result.detections)})")


def test_invalid_boxes_are_counted_not_dropped():
    print("issue 2: invalid coordinates")
    cases = {
        "wrong length": ("face", [1, 2, 3], 0.9),
        "not numbers": ("face", ["a", "b", "c", "d"], 0.9),
        "zero area": ("face", [10, 10, 10, 10], 0.9),
        "inverted to nothing": ("face", [50, 50, 50, 20], 0.9),
        "entirely outside": ("face", [5000, 5000, 5200, 5200], 0.9),
        "unknown kind": ("teapot", [10, 10, 50, 50], 0.9),
    }
    for label, (kind, box, confidence) in cases.items():
        check(validate_detection(kind, box, confidence, 1000, 800) is None,
              f"{label} is rejected as malformed")
    clipped = validate_detection("face", [-5, -5, 100, 120], 0.9, 1000, 800)
    check(clipped is not None and clipped.box == (0.0, 0.0, 100.0, 120.0),
          "a box overshooting the edge slightly is clipped, not discarded")
    inverted = validate_detection("face", [100, 120, 10, 10], 0.9, 1000, 800)
    check(inverted is not None and inverted.box == (10.0, 10.0, 100.0, 120.0),
          "an inverted but non-empty box is normalised")


def test_pass2_metrics_are_separate_from_the_decision():
    """Recovery statistics are reporting. The safety decision must not depend
    on how they come out."""
    print("issue 2: metrics separated from decision")
    with tempfile.TemporaryDirectory() as temporary:
        images = fixtures(Path(temporary), count=8)
        settings = PipelineSettings(strategy="edge1536", two_pass=True)
        provider = ScriptedProvider("p", miss_rates={"small": 1.0, "medium": 0.0,
                                                     "large": 0.0})
        independent = Pass2Provider(provider, correlation=0.0)
        outcomes = [runner.evaluate_image(i, provider, settings, pass2_provider=independent,
                                          model_name="p") for i in images]
        recovered = [o for image in outcomes for o in image.objects if o.recovered_by_pass2]
        check(len(recovered) > 0, f"pass 2 recovered objects to report ({len(recovered)})")
        check(all(image.flagged_manual for image in outcomes
                  if any(o.recovered_by_pass2 for o in image.objects)),
              "every image where pass 2 found a residual was routed to a human")


# ===================================================================== issue 3
def test_budget_is_enforced_not_merely_approved():
    print("issue 3: budget enforcement")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "ledger.json"
        ledger = BudgetLedger(path, max_usd=0.01, run_id="t")
        ledger.record("gemini-helium", tokens_in=1_000_000, tokens_out=0,
                      fallback_tokens_in=0, fallback_tokens_out=0)
        check(abs(ledger.spent_usd - 1.50) < 1e-9,
              f"a million input tokens on helium costs $1.50 (got ${ledger.spent_usd})")
        try:
            ledger.preflight("gemini-helium", tokens_in=1000, tokens_out=100)
            check(False, "preflight refuses a call that would exceed the ceiling")
        except BudgetExceeded:
            check(True, "preflight refuses a call that would exceed the ceiling")


def test_unknown_model_never_bills_at_zero():
    print("issue 3: unknown prices")
    try:
        budget.cost("gemini-99-imaginary", 1000, 100)
        check(False, "an unpriced model raises instead of costing nothing")
    except budget.UnknownPriceError:
        check(True, "an unpriced model raises instead of costing nothing")
    with tempfile.TemporaryDirectory() as temporary:
        ledger = BudgetLedger(Path(temporary) / "l.json", max_usd=5.0)
        try:
            ledger.preflight("gemini-99-imaginary", tokens_in=10, tokens_out=10)
            check(False, "preflight raises for an unpriced model")
        except budget.UnknownPriceError:
            check(True, "preflight raises for an unpriced model")


def test_missing_usage_metadata_charges_the_estimate():
    print("issue 3: missing usage metadata")
    with tempfile.TemporaryDirectory() as temporary:
        ledger = BudgetLedger(Path(temporary) / "l.json", max_usd=5.0)
        charge = ledger.record("gemini-3.1-flash-lite", tokens_in=None, tokens_out=None,
                               fallback_tokens_in=4000, fallback_tokens_out=600)
        check(charge.usd > 0 and charge.estimated,
              f"a response with no usage metadata is charged, and marked estimated "
              f"(${charge.usd:.6f})")
        check(ledger.summary()["usd_from_estimated_usage"] > 0,
              "the report can say how much of the spend was assumed")


def test_failures_and_retries_are_charged():
    print("issue 3: failures and retries")
    with tempfile.TemporaryDirectory() as temporary:
        ledger = BudgetLedger(Path(temporary) / "l.json", max_usd=5.0)
        ledger.record("gemini-3.1-flash-lite", tokens_in=4000, tokens_out=0,
                      fallback_tokens_in=4000, fallback_tokens_out=0,
                      outcome="error", attempt=1)
        ledger.record("gemini-3.1-flash-lite", tokens_in=4000, tokens_out=600,
                      fallback_tokens_in=4000, fallback_tokens_out=600, attempt=2)
        summary = ledger.summary()
        check(summary["failed_calls_charged"] == 1, "a failed attempt is charged")
        check(summary["retries_charged"] == 1, "a retry is charged")
        check(summary["calls"] == 2, "both attempts are on the ledger")


def test_thinking_tokens_are_billed_as_output():
    print("issue 3: thinking tokens")
    with tempfile.TemporaryDirectory() as temporary:
        ledger = BudgetLedger(Path(temporary) / "l.json", max_usd=5.0)
        without = ledger.record("gemini-helium", tokens_in=0, tokens_out=1_000_000,
                                fallback_tokens_in=0, fallback_tokens_out=0)
        with_thinking = ledger.record("gemini-helium", tokens_in=0, tokens_out=0,
                                      fallback_tokens_in=0, fallback_tokens_out=0,
                                      thinking_tokens=1_000_000)
        check(abs(without.usd - with_thinking.usd) < 1e-9,
              "a thinking token costs the same as an output token")
        check(abs(with_thinking.usd - 7.50) < 1e-9,
              f"helium bills 1M thinking tokens at $7.50 (got ${with_thinking.usd})")


def test_ledger_survives_interruption_and_resumes():
    print("issue 3: interrupted and resumed runs")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "ledger.json"
        first = BudgetLedger(path, max_usd=1.0, run_id="r1")
        first.record("gemini-3.1-flash-lite", tokens_in=1_000_000, tokens_out=0,
                     fallback_tokens_in=0, fallback_tokens_out=0)
        spent = first.spent_usd
        del first

        resumed = BudgetLedger(path, max_usd=1.0, run_id="r1")
        check(abs(resumed.spent_usd - spent) < 1e-9,
              f"a resumed run remembers ${spent:.4f} already spent")
        check(abs(resumed.remaining_usd - (1.0 - spent)) < 1e-9,
              "the remaining budget is reduced accordingly")

        try:
            BudgetLedger(path, max_usd=50.0, run_id="r1")
            check(False, "reopening with a raised ceiling is refused")
        except BudgetExceeded:
            check(True, "reopening with a raised ceiling is refused")


def test_budget_stops_a_run_midway():
    print("issue 3: a run stops at the ceiling")
    with tempfile.TemporaryDirectory() as temporary:
        images = fixtures(Path(temporary), count=8)
        ledger = BudgetLedger(Path(temporary) / "l.json", max_usd=0.50)

        # Deliberately NOT a FixedProvider: those register their name as
        # offline, and budget.register_offline_model rightly refuses to let a
        # simulator take a paid model's name. This one just answers, under the
        # paid name, so the ledger prices it as the real thing would be priced.
        class BillingStub:
            name = "gemini-helium"
            bills = True

            def detect(self, tile, *, pass_name="analysis", geometry=None):
                return ProviderResult(detections=[], tokens_in=40_000, tokens_out=2_000)

        provider = BillingStub()
        settings = PipelineSettings(strategy="edge1536", two_pass=False)

        completed, stopped = 0, False
        for image in images:
            try:
                runner.evaluate_image(image, provider, settings,
                                      model_name="gemini-helium", ledger=ledger)
                completed += 1
            except BudgetExceeded:
                stopped = True
                break
        check(stopped, f"the run stopped at the ceiling after {completed} images")
        check(completed > 0, f"it ran before it stopped ({completed} images)")
        # The honest guarantee: a call's cost is only known once it returns, so
        # the ceiling bounds the run rather than each call. No new call may start
        # after the ceiling is reached, which bounds the overshoot at one call.
        summary = ledger.summary()
        check(summary["overshoot_usd"] <= summary["largest_single_call_usd"] + 1e-9,
              f"any overshoot is at most one call "
              f"(${summary['overshoot_usd']:.4f} <= "
              f"${summary['largest_single_call_usd']:.4f})")
        check(ledger.spent_usd > ledger.max_usd,
              "the ceiling was genuinely crossed, so the guarantee is under test")
        try:
            ledger.preflight("gemini-helium", tokens_in=1, tokens_out=1)
            check(False, "no further call is permitted once the ceiling is reached")
        except BudgetExceeded:
            check(True, "no further call is permitted once the ceiling is reached")

        # The other path: a ceiling too small for even one call must stop the
        # run before it spends anything at all.
        tiny = BudgetLedger(Path(temporary) / "tiny.json", max_usd=0.02)
        spent_anything = False
        try:
            runner.evaluate_image(images[0], provider, settings,
                                  model_name="gemini-helium", ledger=tiny)
            spent_anything = True
        except BudgetExceeded:
            pass
        check(not spent_anything and tiny.spent_usd == 0.0,
              f"a ceiling below the cost of one call spends nothing (${tiny.spent_usd:.4f})")


def test_simulator_cannot_impersonate_a_paid_model():
    print("issue 3: simulators cannot take paid names")
    try:
        FixedProvider([], name="gemini-helium")
        check(False, "a simulator is refused a billable model's name")
    except ValueError:
        check(True, "a simulator is refused a billable model's name")
    check(budget.is_billable("gemini-helium"),
          "and the real model keeps its billable price afterwards")


def test_offline_run_refuses_a_billing_model():
    print("issue 3: offline ledger refuses paid models")
    null = NullLedger()
    check(null.preflight("fake", tokens_in=10, tokens_out=10) == 0.0,
          "an offline provider passes preflight")
    try:
        null.preflight("gemini-helium", tokens_in=10, tokens_out=10)
        check(False, "a paid model without a ledger is refused")
    except BudgetExceeded:
        check(True, "a paid model without a ledger is refused")


def test_price_schedule_knows_about_january():
    print("issue 3: dated prices")
    from datetime import date
    december = budget.cost("gemini-3.8-flash", 1_000_000, 0, on=date(2026, 12, 22))
    january = budget.cost("gemini-3.8-flash", 1_000_000, 0, on=date(2027, 1, 1))
    check(abs(december - 0.75) < 1e-9, f"December input price is $0.75 (got ${december})")
    check(abs(january - 1.50) < 1e-9, f"January input price is $1.50 (got ${january})")
    check(abs(january / december - 2.0) < 1e-9, "the 2027-01-01 increase doubles the price")

    helium_dec = budget.cost("gemini-helium", 1_000_000, 0, on=date(2026, 12, 22))
    helium_jan = budget.cost("gemini-helium", 1_000_000, 0, on=date(2027, 1, 1))
    check(abs(helium_dec - helium_jan) < 1e-9, "helium is unaffected by the January change")


def test_retry_overhead_and_contingency_are_separate():
    print("issue 3: overhead vs contingency")
    from datetime import date
    base = budget.estimate_run(images=10, models=["gemini-3.1-flash-lite"],
                               strategies=["edge1536"], retry_overhead=0.0,
                               contingency=0.0, on=date(2026, 12, 22))
    retried = budget.estimate_run(images=10, models=["gemini-3.1-flash-lite"],
                                  strategies=["edge1536"], retry_overhead=0.20,
                                  contingency=0.0, on=date(2026, 12, 22))
    full = budget.estimate_run(images=10, models=["gemini-3.1-flash-lite"],
                               strategies=["edge1536"], retry_overhead=0.20,
                               contingency=0.30, on=date(2026, 12, 22))
    check(abs(retried["subtotal_usd"] - base["subtotal_usd"] * 1.2) < 1e-4,
          "retry overhead scales the per-call subtotal")
    check(abs(full["total_usd"] - retried["subtotal_usd"] * 1.3) < 1e-4,
          "contingency is applied once, on top of the subtotal")
    check(full["assumptions"]["retry_overhead_covers"]
          != full["assumptions"]["contingency_covers"],
          "the estimate states what each allowance covers, separately")


# ===================================================================== issue 4
def _ignored_by_docker(path: str, patterns: list[str]) -> bool:
    """Approximate Docker's build-context exclusion for the patterns we use.

    Docker's matcher is its own; this reimplements the subset present in our
    .dockerignore (directory prefixes, exact names, *.ext and **/name). It is a
    check on our file, not a substitute for a real build -- stated plainly
    because Docker is not available in this session to run one.
    """
    import fnmatch
    parts = path.split("/")
    for pattern in patterns:
        pattern = pattern.rstrip("/")
        if not pattern or pattern.startswith("#"):
            continue
        if pattern.startswith("**/"):
            if any(fnmatch.fnmatch(part, pattern[3:]) for part in parts):
                return True
            continue
        if path == pattern or path.startswith(pattern + "/"):
            return True
        if fnmatch.fnmatch(path, pattern):
            return True
    return False


def test_benchmark_is_outside_the_docker_build_context():
    """DEFECT: the Dockerfile uses COPY . . and .dockerignore did not exclude
    benchmark/, so the claim that it does not ship was false."""
    print("issue 4: docker build context")
    repo = Path(__file__).resolve().parents[2]
    dockerfile = (repo / "Dockerfile").read_text()
    check("COPY . ." in dockerfile,
          "the Dockerfile still copies the whole context (so exclusion is what matters)")

    patterns = [line.strip() for line in (repo / ".dockerignore").read_text().splitlines()
                if line.strip() and not line.strip().startswith("#")]
    import subprocess
    tracked = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True,
                             text=True, check=True).stdout.split()

    leaked = [f for f in tracked
              if (f.startswith("benchmark/") or f in ("review/mcp-phase0-report.md",
                                                      "review/mcp-phase0-addendum.md"))
              and not _ignored_by_docker(f, patterns)]
    check(not leaked, f"no benchmark or review file enters the build context "
                      f"(leaked: {leaked[:5]})")

    kept = [f for f in tracked if f.startswith(("core/", "opal/", "catalog/"))
            and f.endswith(".py") and not _ignored_by_docker(f, patterns)]
    check(len(kept) > 10,
          f"the application's own code is still copied in ({len(kept)} files)")
    check(not _ignored_by_docker("manage.py", patterns), "manage.py is still copied in")
    check(not _ignored_by_docker("requirements.txt", patterns),
          "requirements.txt is still copied in")


def test_application_does_not_import_the_benchmark():
    print("issue 4: no import path from the app")
    repo = Path(__file__).resolve().parents[2]
    offenders = []
    for folder in ("core", "opal", "catalog"):
        for path in (repo / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "benchmark" in text and "import" in text:
                for line in text.splitlines():
                    if "benchmark" in line and line.strip().startswith(("import", "from")):
                        offenders.append(f"{path.relative_to(repo)}: {line.strip()}")
    check(not offenders, f"no application module imports the benchmark ({offenders[:3]})")


def main() -> int:
    for test in (test_pipeline_cannot_reach_ground_truth,
                 test_blind_detector_leaks_under_production_defaults,
                 test_ground_truth_cannot_change_routing,
                 test_runtime_signals_still_flag,
                 test_verification_uncertainty_is_not_silence,
                 test_incomplete_coverage_of_a_detected_object_flags,
                 test_multiple_objects_of_one_kind_are_kept_apart,
                 test_invalid_boxes_are_counted_not_dropped,
                 test_pass2_metrics_are_separate_from_the_decision,
                 test_budget_is_enforced_not_merely_approved,
                 test_unknown_model_never_bills_at_zero,
                 test_missing_usage_metadata_charges_the_estimate,
                 test_failures_and_retries_are_charged,
                 test_thinking_tokens_are_billed_as_output,
                 test_ledger_survives_interruption_and_resumes,
                 test_budget_stops_a_run_midway,
                 test_simulator_cannot_impersonate_a_paid_model,
                 test_offline_run_refuses_a_billing_model,
                 test_price_schedule_knows_about_january,
                 test_retry_overhead_and_contingency_are_separate,
                 test_benchmark_is_outside_the_docker_build_context,
                 test_application_does_not_import_the_benchmark):
        test()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("all isolation / verification / budget regression tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
