"""Cost model for the benchmark run itself.

Prices are USD per million tokens, taken from Google's published pricing page
on 2026-12-22 and recorded here with that date. They are data, not constants:
re-read the page before any paid run, because several 3.x prices change on
2027-01-01 and model identifiers have already shifted twice this year.

The harness never bills anything from this file. It produces the estimate that
must be approved first.
"""
from __future__ import annotations

from dataclasses import dataclass

PRICES_CHECKED_ON = "2026-12-22"
PRICES_SOURCE = "https://aistudio.google.com/docs/pricing"


@dataclass(frozen=True)
class Price:
    model: str
    usd_per_m_input: float
    usd_per_m_output: float
    note: str = ""


PRICES: dict[str, Price] = {
    "gemini-2.5-flash-lite": Price(
        "gemini-2.5-flash-lite", 0.10, 0.40,
        "Cheapest, but access is limited to accounts that already used 2.5 models; "
        "likely unavailable to a new project. Verify before relying on it."),
    "gemini-3.1-flash-lite": Price("gemini-3.1-flash-lite", 0.25, 1.50),
    "gemini-3.5-flash-lite": Price("gemini-3.5-flash-lite", 0.30, 2.50),
    "gemini-3.6-flash": Price("gemini-3.6-flash", 0.75, 3.75,
                              "Rises to 1.50 / 7.50 on 2027-01-01."),
    "gemini-3.8-flash": Price("gemini-3.8-flash", 0.75, 3.75,
                              "Rises to 1.50 / 7.50 on 2027-01-01."),
    "gemini-helium": Price("gemini-helium", 1.50, 7.50,
                           "Google's own detection examples use this model."),
    "gemini-3.1-pro-preview": Price("gemini-3.1-pro-preview", 2.00, 12.00,
                                    "Prices shown are for prompts up to 200k tokens."),
    "local-yunet": Price("local-yunet", 0.0, 0.0, "Runs on this machine; no API cost."),
    "fake": Price("fake", 0.0, 0.0, "Offline harness self-test; never bills."),
}

#: Measured from the prompt files in benchmark/prompts/, not guessed.
#: Set by the runner at load time; this is the fallback if prompts are absent.
DEFAULT_PROMPT_TOKENS = 900
DEFAULT_CONTEXT_TOKENS = 200
DEFAULT_OUTPUT_TOKENS_ANALYSIS = 600
DEFAULT_OUTPUT_TOKENS_VERIFY = 150


def cost(model: str, tokens_in: int, tokens_out: int) -> float:
    price = PRICES.get(model)
    if price is None:
        raise KeyError(f"no recorded price for {model!r}; add it from {PRICES_SOURCE}")
    return (tokens_in / 1e6) * price.usd_per_m_input + (tokens_out / 1e6) * price.usd_per_m_output


def estimate_run(*, images: int, models: list[str], strategies: list[str],
                 image_size: tuple[int, int] = (4000, 3000),
                 two_pass: bool = True, prompt_tokens: int = DEFAULT_PROMPT_TOKENS,
                 context_tokens: int = DEFAULT_CONTEXT_TOKENS,
                 retry_overhead: float = 0.20) -> dict:
    """Estimate the whole benchmark matrix before a single call is made."""
    from . import strategies as strategy_module

    cells, total = [], 0.0
    for model in models:
        if PRICES[model].usd_per_m_input == 0.0:
            cells.append({"model": model, "strategy": "n/a", "images": images,
                          "usd": 0.0, "note": PRICES[model].note or "no API cost"})
            continue
        for strategy in strategies:
            image_tokens = strategy_module.estimate_strategy_tokens(*image_size, strategy)
            tiles = len(strategy_module.prepare(
                __import__("PIL.Image", fromlist=["Image"]).new("RGB", image_size), strategy))
            pass1_in = image_tokens + (prompt_tokens + context_tokens) * tiles
            pass1_out = DEFAULT_OUTPUT_TOKENS_ANALYSIS * tiles
            pass2_in = (image_tokens + prompt_tokens * tiles) if two_pass else 0
            pass2_out = (DEFAULT_OUTPUT_TOKENS_VERIFY * tiles) if two_pass else 0
            per_image = cost(model, pass1_in + pass2_in, pass1_out + pass2_out)
            cell_cost = per_image * images * (1.0 + retry_overhead)
            total += cell_cost
            cells.append({
                "model": model, "strategy": strategy, "images": images, "tiles": tiles,
                "tokens_in_per_image": pass1_in + pass2_in,
                "tokens_out_per_image": pass1_out + pass2_out,
                "usd_per_image": round(per_image, 6),
                "usd": round(cell_cost, 4),
                "note": PRICES[model].note,
            })
    return {
        "prices_checked_on": PRICES_CHECKED_ON, "prices_source": PRICES_SOURCE,
        "assumptions": {
            "image_size": list(image_size), "two_pass": two_pass,
            "prompt_tokens": prompt_tokens, "context_tokens": context_tokens,
            "output_tokens_analysis": DEFAULT_OUTPUT_TOKENS_ANALYSIS,
            "output_tokens_verify": DEFAULT_OUTPUT_TOKENS_VERIFY,
            "retry_overhead": retry_overhead,
        },
        "cells": cells,
        "total_usd": round(total, 4),
    }
