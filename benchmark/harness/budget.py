"""Cost model for the benchmark run itself.

Prices are USD per million tokens, taken from Google's published pricing page
and recorded here **with the date they were read and the date each becomes
effective**. Several 3.x prices rise on 2027-01-01, which matters directly: a
pilot run in late December and the same run in January are not the same bill.
So a price is not a single pair of numbers but a small schedule, and an estimate
is always made as of a date.

Two rules hold throughout this module:

* An unknown model raises. It is never billed at zero. A new identifier in
  configuration must stop the run, because a silently free paid model produces a
  ledger that disagrees with the invoice.
* ``is_billable`` is derived from the price table, not from a flag on the
  provider, so a provider cannot describe itself as free.

This file produces estimates. ``ledger.py`` is what enforces them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from PIL import Image

PRICES_CHECKED_ON = "2026-12-22"
PRICES_SOURCE = "https://aistudio.google.com/docs/pricing"


class UnknownPriceError(KeyError):
    """Raised for a model with no recorded price. Never resolved to zero."""


@dataclass(frozen=True)
class PriceWindow:
    """A price that applies from ``effective_from`` until the next window."""
    effective_from: date
    usd_per_m_input: float
    usd_per_m_output: float


@dataclass(frozen=True)
class Price:
    model: str
    windows: tuple[PriceWindow, ...]
    note: str = ""
    #: False only for things that genuinely cannot bill: local computation and
    #: the offline test doubles.
    billable: bool = True

    def at(self, on: date) -> PriceWindow:
        applicable = [w for w in self.windows if w.effective_from <= on]
        if not applicable:
            # Asked for a date before any recorded window: charge the earliest
            # known price rather than nothing.
            return min(self.windows, key=lambda w: w.effective_from)
        return max(applicable, key=lambda w: w.effective_from)


def _flat(model: str, input_usd: float, output_usd: float, note: str = "",
          billable: bool = True) -> Price:
    return Price(model, (PriceWindow(date(2026, 1, 1), input_usd, output_usd),), note, billable)


PRICES: dict[str, Price] = {
    "gemini-2.5-flash-lite": _flat(
        "gemini-2.5-flash-lite", 0.10, 0.40,
        "Cheapest, but access is limited to accounts that already used 2.5 models; "
        "likely unavailable to a new project. Verify before relying on it."),
    "gemini-3.1-flash-lite": _flat("gemini-3.1-flash-lite", 0.25, 1.50),
    "gemini-3.5-flash-lite": _flat("gemini-3.5-flash-lite", 0.30, 2.50),
    "gemini-3.6-flash": Price(
        "gemini-3.6-flash",
        (PriceWindow(date(2026, 1, 1), 0.75, 3.75),
         PriceWindow(date(2027, 1, 1), 1.50, 7.50)),
        "Doubles on 2027-01-01."),
    "gemini-3.8-flash": Price(
        "gemini-3.8-flash",
        (PriceWindow(date(2026, 1, 1), 0.75, 3.75),
         PriceWindow(date(2027, 1, 1), 1.50, 7.50)),
        "Doubles on 2027-01-01."),
    "gemini-helium": _flat("gemini-helium", 1.50, 7.50,
                           "Google's own detection examples use this model."),
    "gemini-3.1-pro-preview": _flat("gemini-3.1-pro-preview", 2.00, 12.00,
                                    "Prices shown are for prompts up to 200k tokens."),
    "gemini-4-carbon": _flat("gemini-4-carbon", 4.00, 20.00),
    "local-yunet": _flat("local-yunet", 0.0, 0.0,
                         "Runs on this machine; no API cost.", billable=False),
    "fake": _flat("fake", 0.0, 0.0, "Offline harness self-test; never bills.",
                  billable=False),
}

#: Output pricing covers reasoning/thinking tokens where a provider bills them,
#: so thinking tokens are added to the output count rather than priced apart.
#: Recorded here because it is an assumption that must be re-checked, not a fact
#: that can be derived from the response.
THINKING_BILLED_AS_OUTPUT = True

DEFAULT_PROMPT_TOKENS = 900
DEFAULT_CONTEXT_TOKENS = 200
DEFAULT_OUTPUT_TOKENS_ANALYSIS = 600
DEFAULT_OUTPUT_TOKENS_VERIFY = 150

#: Per-call retries: a request that fails and is sent again. Already inside
#: every per-cell figure estimate_run produces.
DEFAULT_RETRY_OVERHEAD = 0.20

#: Whole-cell re-runs: a prompt revision, a dataset correction, a strategy bug
#: found mid-run. Not a bigger retry allowance -- a different event, at a
#: different granularity, which is why it is applied once at the end and named
#: separately rather than folded into the per-call figure.
DEFAULT_CONTINGENCY = 0.30


def register_offline_model(name: str) -> None:
    """Record a simulator's name as non-billing.

    Offline test doubles invent their own names ("blind", "fixed"), and an
    unpriced name must otherwise raise -- that strictness is the point, because
    a paid model missing from the table would otherwise bill at zero.

    Registration is refused for any name that already carries a billable price,
    so a simulator cannot disguise itself as a paid model and spend nothing on
    paper while the real one spends money.
    """
    existing = PRICES.get(name)
    if existing is not None:
        if existing.billable:
            raise ValueError(
                f"{name!r} is a billable model; it cannot be registered as offline.")
        return
    PRICES[name] = _flat(name, 0.0, 0.0, "Offline simulator; never bills.", billable=False)


def get_price(model: str) -> Price:
    price = PRICES.get(model)
    if price is None:
        raise UnknownPriceError(
            f"no recorded price for {model!r}. Add it from {PRICES_SOURCE} before running: "
            "an unpriced model is never billed at zero.")
    return price


def is_billable(model: str) -> bool:
    return get_price(model).billable


def cost(model: str, tokens_in: int, tokens_out: int, *, on: date | None = None) -> float:
    window = get_price(model).at(on or date.today())
    return ((tokens_in / 1e6) * window.usd_per_m_input
            + (tokens_out / 1e6) * window.usd_per_m_output)


def per_image_tokens(image_size: tuple[int, int], strategy: str, *, two_pass: bool,
                     prompt_tokens: int = DEFAULT_PROMPT_TOKENS,
                     context_tokens: int = DEFAULT_CONTEXT_TOKENS) -> dict:
    """Token counts for one image under one strategy, pass 1 and pass 2 together."""
    from . import strategies as strategy_module

    image_tokens = strategy_module.estimate_strategy_tokens(*image_size, strategy)
    tiles = len(strategy_module.prepare(Image.new("RGB", image_size), strategy))
    pass1_in = image_tokens + (prompt_tokens + context_tokens) * tiles
    pass1_out = DEFAULT_OUTPUT_TOKENS_ANALYSIS * tiles
    pass2_in = (image_tokens + prompt_tokens * tiles) if two_pass else 0
    pass2_out = (DEFAULT_OUTPUT_TOKENS_VERIFY * tiles) if two_pass else 0
    return {"tiles": tiles,
            "pass1_in": pass1_in, "pass1_out": pass1_out,
            "pass2_in": pass2_in, "pass2_out": pass2_out,
            "tokens_in": pass1_in + pass2_in, "tokens_out": pass1_out + pass2_out}


def estimate_run(*, images: int, models: list[str], strategies: list[str],
                 image_size: tuple[int, int] = (4000, 3000),
                 two_pass: bool = True, prompt_tokens: int = DEFAULT_PROMPT_TOKENS,
                 context_tokens: int = DEFAULT_CONTEXT_TOKENS,
                 retry_overhead: float = DEFAULT_RETRY_OVERHEAD,
                 contingency: float = 0.0,
                 on: date | None = None) -> dict:
    """Estimate the whole matrix before a single call is made.

    ``retry_overhead`` and ``contingency`` are deliberately separate; see the
    module docstring for why. ``on`` selects which price window applies, so an
    estimate for a January run is not quietly made at December prices.
    """
    as_of = on or date.today()
    cells, total = [], 0.0
    for model in models:
        price = get_price(model)
        if not price.billable:
            cells.append({"model": model, "strategy": "n/a", "images": images,
                          "usd": 0.0, "note": price.note or "no API cost"})
            continue
        window = price.at(as_of)
        for strategy in strategies:
            tokens = per_image_tokens(image_size, strategy, two_pass=two_pass,
                                      prompt_tokens=prompt_tokens,
                                      context_tokens=context_tokens)
            per_image = cost(model, tokens["tokens_in"], tokens["tokens_out"], on=as_of)
            cell_cost = per_image * images * (1.0 + retry_overhead)
            total += cell_cost
            cells.append({
                "model": model, "strategy": strategy, "images": images,
                "tiles": tokens["tiles"],
                "tokens_in_per_image": tokens["tokens_in"],
                "tokens_out_per_image": tokens["tokens_out"],
                "usd_per_image": round(per_image, 6),
                "usd": round(cell_cost, 4),
                "price_window": {"effective_from": window.effective_from.isoformat(),
                                 "input": window.usd_per_m_input,
                                 "output": window.usd_per_m_output},
                "note": price.note,
            })
    subtotal = total
    return {
        "prices_checked_on": PRICES_CHECKED_ON, "prices_source": PRICES_SOURCE,
        "estimated_as_of": as_of.isoformat(),
        "assumptions": {
            "image_size": list(image_size), "two_pass": two_pass,
            "prompt_tokens": prompt_tokens, "context_tokens": context_tokens,
            "output_tokens_analysis": DEFAULT_OUTPUT_TOKENS_ANALYSIS,
            "output_tokens_verify": DEFAULT_OUTPUT_TOKENS_VERIFY,
            "retry_overhead": retry_overhead,
            "retry_overhead_covers": "per-call retries of failed requests",
            "contingency": contingency,
            "contingency_covers": "whole-cell re-runs after a prompt, dataset or code fix",
            "thinking_billed_as_output": THINKING_BILLED_AS_OUTPUT,
        },
        "cells": cells,
        "subtotal_usd": round(subtotal, 4),
        "contingency_usd": round(subtotal * contingency, 4),
        "total_usd": round(subtotal * (1.0 + contingency), 4),
    }
