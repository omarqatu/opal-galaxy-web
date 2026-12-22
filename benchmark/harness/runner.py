"""The evaluation layer: runs the pipeline, then scores it against ground truth.

The split matters more than it looks. Everything that *decides* -- detection,
redaction, whether an image needs a human -- happens in ``pipeline.analyse``,
which has no access to annotations. This module is the only place that opens
``EvaluationImage.objects``, and it does so strictly after the decision has been
made and recorded.

So ground truth can change the numbers in the report, and can change nothing
else. That is asserted directly in the self-tests: the same pixels and the same
detector output must produce the same routing decision under two different
answer keys.

Simulated providers do need the truth, to invent plausible answers. They receive
it here, through ``bind_truth``, before the pipeline is invoked -- never through
the pipeline, which has no parameter for it.
"""
from __future__ import annotations

import dataclasses

from . import pipeline as pipeline_module
from .dataset import EvaluationImage
from .ledger import BudgetLedger, NullLedger
from .metrics import COVERAGE_PASS, MATCH_IOU, ImageOutcome, ObjectOutcome, \
    coverage_by_mask, iou
from .pipeline import PipelineSettings
from .providers.base import NON_REDACTED_KINDS
from .redact import load_oriented
from .store import ResultStore

#: Kept as an alias: the settings object is now shared with the pipeline.
RunSettings = PipelineSettings


def truth_for(image: EvaluationImage) -> list[dict]:
    """Ground truth in the shape simulated providers expect."""
    return [{"id": f"{image.image_id}:{index}", "kind": obj.kind,
             "size": obj.size, "box": obj.box}
            for index, obj in enumerate(image.objects)]


def _bind(provider, objects) -> None:
    """Give a simulated provider its answer key.

    Real providers have no ``bind_truth``, so this is a no-op for them. It is
    called here, in the evaluation layer, and never from the pipeline.
    """
    if hasattr(provider, "bind_truth"):
        provider.bind_truth(objects)


def evaluate_image(image: EvaluationImage, provider, settings: PipelineSettings, *,
                   pass2_provider=None, model_name: str = "",
                   ledger: BudgetLedger | None = None,
                   store: ResultStore | None = None) -> ImageOutcome:
    # Checked before anything is called, so a resumed image costs nothing
    # rather than being re-requested and thrown away.
    if store is not None:
        done = store.get(model_name or getattr(provider, "name", "?"),
                         settings.strategy, image.image_id)
        if done is not None:
            return done

    objects = truth_for(image)
    _bind(provider, objects)
    if pass2_provider is not None:
        _bind(pass2_provider, objects)

    original = load_oriented(image.path)
    result = pipeline_module.analyse(
        original, provider, settings, pass2_provider=pass2_provider,
        ledger=ledger or NullLedger(), model_name=model_name,
        image_ref=image.image_id)

    outcome = _score(image, result, settings, model_name=model_name)
    if store is not None:
        store.add(outcome)
    return outcome


def _score(image: EvaluationImage, result: pipeline_module.PipelineResult,
           settings: PipelineSettings, *, model_name: str) -> ImageOutcome:
    """Compare what the pipeline did against what was actually in the picture."""
    outcome = ImageOutcome(
        image_id=image.image_id, strategy=settings.strategy,
        model=model_name or "?",
        flagged_manual=result.needs_manual_review,
        review_reasons=list(result.review_reasons),
        pixels_changed_outside=result.pixels_changed_outside,
        tokens_in=result.tokens_in, tokens_out=result.tokens_out,
        cost_usd=result.cost_usd, seconds=result.seconds, error=result.error)

    if result.error:
        return outcome

    detections = [d for d in result.detections if d.kind not in NON_REDACTED_KINDS]
    truth_objects = [o for o in image.objects if o.kind not in NON_REDACTED_KINDS]

    for obj in truth_objects:
        best = max((iou(obj.box, d.box) for d in detections if d.kind == obj.kind),
                   default=0.0)
        covered = coverage_by_mask(obj.box, result.mask) if result.mask is not None else 0.0
        detected = best >= MATCH_IOU
        recovered = (not detected) and any(
            d.kind == obj.kind and iou(obj.box, d.box) >= MATCH_IOU
            for d in result.pass2_detections)
        outcome.objects.append(ObjectOutcome(
            image_id=image.image_id, kind=obj.kind, size=obj.size,
            coverage=covered, best_iou=best, detected=detected,
            redacted=covered >= COVERAGE_PASS,
            recovered_by_pass2=recovered,
            flagged_manual=result.needs_manual_review))

    outcome.detections = len(detections)
    outcome.false_positives = sum(
        1 for d in detections
        if max((iou(o.box, d.box) for o in truth_objects if o.kind == d.kind),
               default=0.0) < MATCH_IOU)
    return outcome


def replace_strategy(settings: PipelineSettings, strategy: str) -> PipelineSettings:
    return dataclasses.replace(settings, strategy=strategy)


def run_matrix(images: list[EvaluationImage], provider_factory, *, strategies: list[str],
               settings: PipelineSettings | None = None, pass2_factory=None,
               model_name: str = "", ledger: BudgetLedger | None = None,
               store: ResultStore | None = None,
               on_stop=None) -> dict[str, list[ImageOutcome]]:
    """One list of outcomes per strategy, over the same images and provider.

    If the budget stops the run, whatever was completed is returned rather than
    discarded: the partial report is what the spend actually bought.
    """
    from .ledger import BudgetExceeded

    base = settings or PipelineSettings()
    results: dict[str, list[ImageOutcome]] = {}
    for strategy in strategies:
        run_settings = replace_strategy(base, strategy)
        provider = provider_factory()
        pass2 = pass2_factory(provider) if pass2_factory else None
        collected: list[ImageOutcome] = []
        results[strategy] = collected
        for image in images:
            try:
                collected.append(evaluate_image(
                    image, provider, run_settings, pass2_provider=pass2,
                    model_name=model_name or getattr(provider, "name", "?"),
                    ledger=ledger, store=store))
            except BudgetExceeded as stop:
                if on_stop is not None:
                    on_stop(stop, strategy, image.image_id)
                return results
    return results


def run_image(image: EvaluationImage, provider, settings, *, pass2_provider=None,
              model_name: str = "", ledger=None) -> ImageOutcome:
    """Alias kept so the self-tests read naturally."""
    return evaluate_image(image, provider, settings, pass2_provider=pass2_provider,
                          model_name=model_name, ledger=ledger)
