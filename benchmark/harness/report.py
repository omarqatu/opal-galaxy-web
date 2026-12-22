"""Markdown report. Raw counts next to every rate, intervals on every proportion."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .metrics import pass2_independence, summarise


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def render(dataset_summary: dict, results: dict[str, dict[str, list]],
           *, budget: dict | None = None, notes: list[str] | None = None) -> str:
    lines = ["# Field gallery privacy benchmark", "",
             f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}", "",
             "## Evaluation set", "",
             f"- Images: **{dataset_summary['images']}** "
             f"({dataset_summary['clean_controls']} clean controls)",
             f"- Annotated objects: **{dataset_summary['objects']}**",
             f"- By tier: {dataset_summary['by_tier']}", ""]
    for kind, sizes in sorted(dataset_summary["by_kind_and_size"].items()):
        lines.append(f"  - {kind}: {sizes}")
    lines += ["", "## Results", ""]

    for model, per_strategy in results.items():
        lines += [f"### {model}", ""]
        for strategy, outcomes in per_strategy.items():
            stats = summarise(outcomes)
            image_stats, pixels = stats["per_image"], stats["pixel_preservation"]
            lines += [
                f"#### strategy `{strategy}`", "",
                f"- Images with a leak: **{image_stats['images_with_a_leak']}"
                f" / {image_stats['images_with_sensitive_objects']}**"
                f" ({_pct(image_stats['leak_rate'])}, 95% CI "
                f"{_pct(image_stats['leak_ci95'][0])}–{_pct(image_stats['leak_ci95'][1])})",
                f"- Clean control images disturbed: **{pixels['clean_images_touched']}"
                f" / {pixels['clean_images_total']}**",
                f"- Pixels changed outside redaction: **{pixels['total_pixels_changed_outside']}**"
                " (must be 0)",
                f"- Routed to manual review: {stats['manual_review']['images_flagged']}"
                f" ({_pct(stats['manual_review']['flag_rate'])})",
                f"- Cost: ${stats['cost']['usd']:.4f} over {stats['cost']['images']} images"
                f" ({stats['cost']['seconds_per_image']:.2f} s/image)", "",
                "| kind | size | n | detected | redacted | leaked | saved by flag | leak rate (95% CI) |",
                "|---|---|---:|---:|---:|---:|---:|---|"]
            for row in stats["per_object"]:
                lines.append(
                    f"| {row['kind']} | {row['size']} | {row['total']} | {row['detected']} "
                    f"| {row['redacted']} | **{row['leaked']}** | {row['saved_by_flag']} "
                    f"| {_pct(row['leak_rate'])} "
                    f"({_pct(row['leak_ci95'][0])}–{_pct(row['leak_ci95'][1])}) |")
            independence = pass2_independence(outcomes)
            rate = independence["conditional_recovery_rate"]
            lines += ["",
                      "**Second pass.** Of the "
                      f"{independence['objects_missed_by_pass1']} objects the first pass missed, "
                      f"the verification pass found **{independence['recovered_by_pass2']}**"
                      + (f" ({_pct(rate)}, 95% CI {_pct(independence['recovery_ci95'][0])}"
                         f"–{_pct(independence['recovery_ci95'][1])})." if rate is not None
                         else " (no objects were missed, so independence is untested).")
                      + " " + independence["interpretation"], ""]
            if stats["errors"]:
                lines += [f"**Errors:** {len(stats['errors'])}", ""]

    if budget:
        lines += ["## Spend", "",
                  f"- Prices checked on {budget['prices_checked_on']} ({budget['prices_source']})",
                  f"- Estimated total: **${budget['total_usd']:.2f}**", ""]
    if notes:
        lines += ["## Notes", ""] + [f"- {note}" for note in notes] + [""]
    lines += ["## Reading this report", "",
              "- A leak is an annotated sensitive object left visible in an image the "
              "pipeline did **not** route to manual review. An uncovered object in a "
              "flagged image is counted separately, under *saved by flag*.",
              "- Pixel preservation is measured on decoded arrays before any lossy save. "
              "Encoder noise is reported separately and is never counted as a defect.",
              "- No result here licenses an architecture that assumes perfect detection.", ""]
    return "\n".join(lines)


def write_json(path, dataset_summary, results, budget=None):
    payload = {"dataset": dataset_summary, "budget": budget, "models": {}}
    for model, per_strategy in results.items():
        payload["models"][model] = {
            strategy: {"summary": summarise(outcomes),
                       "pass2": pass2_independence(outcomes)}
            for strategy, outcomes in per_strategy.items()}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    return payload
