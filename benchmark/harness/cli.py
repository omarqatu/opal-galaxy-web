"""Command line entry point.

    python -m benchmark.harness.cli --manifest <path> --provider fake
    python -m benchmark.harness.cli --estimate-only --images 200

The default provider is offline. A billing provider is refused unless the
budget approval token is present, so there is no way to start a paid run by
forgetting a flag.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import dataset, report
from .budget import estimate_run
from .config import CANDIDATE_MODELS, DEFAULT_STRATEGIES
from .providers.fake import Pass2Provider, ScriptedProvider
from .redact import RedactionSettings
from .runner import RunSettings, run_matrix


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="benchmark", description=__doc__)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--provider", default="fake",
                        choices=["fake", "gemini", "local-yunet"])
    parser.add_argument("--model", default=CANDIDATE_MODELS["cheap"])
    parser.add_argument("--strategies", nargs="+", default=list(DEFAULT_STRATEGIES))
    parser.add_argument("--out", type=Path, default=Path("benchmark/runs"))
    parser.add_argument("--redaction-style", default="solid",
                        choices=["solid", "pixelate", "blur"])
    parser.add_argument("--margin", type=float, default=0.18)
    parser.add_argument("--no-second-pass", action="store_true")
    parser.add_argument("--budget-approved", default=None,
                        help="YYYY-MM-DD:<approver>; required for a billing provider")
    parser.add_argument("--estimate-only", action="store_true")
    parser.add_argument("--images", type=int, default=200,
                        help="image count for --estimate-only")
    parser.add_argument("--pass2-correlation", type=float, default=0.85,
                        help="offline only: how much pass 2 shares pass 1's blind spots")
    return parser


def main(argv=None) -> int:
    arguments = build_parser().parse_args(argv)

    if arguments.estimate_only:
        estimate = estimate_run(
            images=arguments.images,
            models=[CANDIDATE_MODELS["cheap"], CANDIDATE_MODELS["strong"],
                    CANDIDATE_MODELS["detection_reference"], CANDIDATE_MODELS["local"]],
            strategies=arguments.strategies,
            two_pass=not arguments.no_second_pass)
        print(json.dumps(estimate, indent=2))
        return 0

    if not arguments.manifest:
        print("--manifest is required unless --estimate-only is given")
        return 2

    images = dataset.load(arguments.manifest)
    summary = dataset.describe(images)

    if arguments.provider == "fake":
        def factory():
            return ScriptedProvider(arguments.model)
        def pass2(provider):
            return Pass2Provider(provider, correlation=arguments.pass2_correlation)
        model_name = "fake"
    elif arguments.provider == "gemini":
        from .providers.gemini import GeminiProvider
        def factory():
            return GeminiProvider(arguments.model, budget_approval=arguments.budget_approved)
        def pass2(provider):
            return provider
        model_name = arguments.model
    else:
        from .providers.local_yunet import YuNetProvider
        def factory():
            return YuNetProvider()
        pass2 = None
        model_name = "local-yunet"

    settings = RunSettings(
        redaction=RedactionSettings(style=arguments.redaction_style, margin=arguments.margin),
        two_pass=not arguments.no_second_pass)
    results = {model_name: run_matrix(images, factory, strategies=arguments.strategies,
                                      settings=settings,
                                      pass2_factory=pass2 if not arguments.no_second_pass else None,
                                      model_name=model_name)}

    arguments.out.mkdir(parents=True, exist_ok=True)
    markdown = report.render(summary, results)
    (arguments.out / "report.md").write_text(markdown, encoding="utf-8")
    report.write_json(arguments.out / "results.json", summary, results)
    print(markdown)
    print(f"\nwritten to {arguments.out}/report.md and {arguments.out}/results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
