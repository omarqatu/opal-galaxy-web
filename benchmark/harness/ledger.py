"""Spend enforcement.

An approval token says *that* spending is allowed. It says nothing about *how
much*, and a dated string cannot stop a loop that calls an API ten thousand
times. This module is the part that actually stops.

The design is pessimistic throughout, because every failure mode here costs the
operator real money:

* **Preflight before every billable call.** The call is refused if the worst
  case would carry the run past its ceiling. Refusing is cheap; discovering the
  overspend afterwards is not. The projection is multiplied by
  ``PREFLIGHT_SAFETY_FACTOR`` first, because a token estimate made before the
  call is a guess and a low guess is the dangerous direction to be wrong in.

* **The ceiling bounds the run, not every individual call.** A call's true cost
  is only known from the response, so the last call before the ceiling can
  carry the total past it. What is guaranteed is that no *new* call starts once
  the ceiling is reached, so the overshoot is at most one call. ``summary()``
  reports it as ``overshoot_usd`` rather than hiding it, and an overshoot larger
  than the safety factor anticipated means the token estimates are wrong and
  should be re-derived before the next run.
* **Every attempt is charged, including failures and retries.** A request that
  reached the provider and came back as a 500 has still consumed input tokens.
  Charging only successes would let a retry storm run up a bill invisibly.
* **Missing usage metadata charges the estimate, not zero.** A response that
  omits its token counts is not free; treating it as free is how a ledger drifts
  away from the invoice.
* **An unknown model price is an error, never zero.** A new identifier appearing
  in configuration must stop the run, not silently bill at nothing.

State is persisted after every record, so an interrupted run resumes with its
spend intact rather than starting again from zero.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .budget import UnknownPriceError, cost, is_billable


#: Preflight projections are deliberately pessimistic. Actual usage regularly
#: exceeds a pre-call estimate -- a verbose response, an unexpected retry inside
#: the SDK, a model that thinks for longer than usual.
PREFLIGHT_SAFETY_FACTOR = 3.0


class BudgetExceeded(RuntimeError):
    """Raised instead of making a call that could carry the run past its ceiling."""


@dataclass
class Charge:
    model: str
    tokens_in: int
    tokens_out: int
    usd: float
    pass_name: str
    attempt: int
    estimated: bool          # True when usage metadata was missing and we assumed
    outcome: str             # ok | error | malformed
    image_ref: str = ""
    at: float = field(default_factory=time.time)


class BudgetLedger:
    """Persistent, append-only record of what a run has spent.

    Not thread-safe by design: the benchmark runs one call at a time, and a
    ledger that silently tolerated concurrent writers would be a worse problem
    than one that does not support them.
    """

    def __init__(self, path: str | Path | None, *, max_usd: float, run_id: str = "default"):
        if max_usd <= 0:
            raise ValueError("max_usd must be positive; a zero ceiling cannot authorise a run")
        self.path = Path(path) if path else None
        self.max_usd = float(max_usd)
        self.run_id = run_id
        self.charges: list[Charge] = []
        self._spent = 0.0
        if self.path and self.path.exists():
            self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        stored_max = data.get("max_usd")
        if stored_max is not None and abs(float(stored_max) - self.max_usd) > 1e-9:
            raise BudgetExceeded(
                f"{self.path} was written with a ceiling of ${float(stored_max):.4f}, but this "
                f"run was given ${self.max_usd:.4f}. Raising a ceiling mid-run is exactly the "
                "mistake this check exists to catch: start a new ledger, or restate the "
                "original ceiling deliberately.")
        self.charges = [Charge(**entry) for entry in data.get("charges", [])]
        self._spent = sum(charge.usd for charge in self.charges)

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": self.run_id, "max_usd": self.max_usd,
            "spent_usd": round(self._spent, 6),
            "charges": [asdict(charge) for charge in self.charges],
        }
        # Written to a sibling temporary file and moved into place, so an
        # interruption mid-write cannot leave a truncated ledger that would
        # read back as a smaller spend than actually occurred.
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.path.parent,
            prefix=self.path.name + ".", suffix=".tmp", delete=False)
        try:
            json.dump(payload, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        os.replace(handle.name, self.path)

    # ------------------------------------------------------------- accounting
    @property
    def spent_usd(self) -> float:
        return self._spent

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.max_usd - self._spent)

    def preflight(self, model: str, *, tokens_in: int, tokens_out: int,
                  pass_name: str = "analysis") -> float:
        """Price the worst case for one call and refuse it if it would overrun.

        Raises UnknownPriceError for a model with no recorded price: a paid
        model that is not in the table must stop the run, because billing it at
        zero is how a ledger silently under-reports.
        """
        projected = cost(model, tokens_in, tokens_out)      # raises on unknown model
        if not is_billable(model):
            return 0.0
        worst_case = projected * PREFLIGHT_SAFETY_FACTOR
        if self._spent + worst_case > self.max_usd + 1e-9:
            raise BudgetExceeded(
                f"Refused before calling: {model} {pass_name} is projected at "
                f"${projected:.4f} (worst case ${worst_case:.4f}); ${self._spent:.4f} of the "
                f"${self.max_usd:.4f} ceiling is already spent, leaving "
                f"${self.remaining_usd:.4f}.")
        return projected

    def record(self, model: str, *, tokens_in: int | None, tokens_out: int | None,
               fallback_tokens_in: int, fallback_tokens_out: int,
               pass_name: str = "analysis", attempt: int = 1, outcome: str = "ok",
               thinking_tokens: int = 0, image_ref: str = "") -> Charge:
        """Charge one attempt. Called for failures and retries as well as successes.

        ``tokens_in``/``tokens_out`` are the provider's own reported usage. When
        either is None the fallback estimate is charged instead and the entry is
        marked ``estimated``, so the report can say how much of the total was
        measured and how much assumed.

        ``thinking_tokens`` are added to the output count: providers that bill
        reasoning do so at the output rate, and omitting them under-reports.
        """
        estimated = tokens_in is None or tokens_out is None
        actual_in = int(tokens_in) if tokens_in is not None else int(fallback_tokens_in)
        actual_out = int(tokens_out) if tokens_out is not None else int(fallback_tokens_out)
        actual_out += int(thinking_tokens or 0)

        charge = Charge(
            model=model, tokens_in=actual_in, tokens_out=actual_out,
            usd=cost(model, actual_in, actual_out), pass_name=pass_name, attempt=attempt,
            estimated=estimated, outcome=outcome, image_ref=image_ref)
        self.charges.append(charge)
        self._spent += charge.usd
        self._save()
        return charge

    # ----------------------------------------------------------------- report
    def summary(self) -> dict:
        billable = [c for c in self.charges if c.usd > 0]
        return {
            "run_id": self.run_id,
            "max_usd": round(self.max_usd, 4),
            "spent_usd": round(self._spent, 6),
            "remaining_usd": round(self.remaining_usd, 6),
            "overshoot_usd": round(max(0.0, self._spent - self.max_usd), 6),
            "largest_single_call_usd": round(
                max((c.usd for c in self.charges), default=0.0), 6),
            "calls": len(self.charges),
            "billable_calls": len(billable),
            "failed_calls_charged": len([c for c in self.charges if c.outcome != "ok"]),
            "retries_charged": len([c for c in self.charges if c.attempt > 1]),
            "estimated_entries": len([c for c in self.charges if c.estimated]),
            "usd_from_estimated_usage": round(
                sum(c.usd for c in self.charges if c.estimated), 6),
            "by_model": {
                model: round(sum(c.usd for c in self.charges if c.model == model), 6)
                for model in sorted({c.model for c in self.charges})},
        }


class NullLedger(BudgetLedger):
    """For offline runs. Records nothing and refuses nothing, because nothing bills.

    It still raises on an unknown *paid* model, so a configuration mistake is
    caught during a free dry run rather than during a paid one.
    """

    def __init__(self):
        super().__init__(None, max_usd=float("inf"), run_id="offline")

    def preflight(self, model, *, tokens_in=0, tokens_out=0, pass_name="analysis") -> float:
        if is_billable(model):
            raise BudgetExceeded(
                f"{model} bills, but this run was given no budget ledger. "
                "Construct a BudgetLedger with an explicit max_usd.")
        try:
            return cost(model, tokens_in, tokens_out)
        except UnknownPriceError:
            raise

    def record(self, model, **kwargs) -> Charge:          # noqa: D102
        if is_billable(model):
            raise BudgetExceeded(f"{model} bills; a NullLedger cannot account for it.")
        return Charge(model=model, tokens_in=0, tokens_out=0, usd=0.0,
                      pass_name=kwargs.get("pass_name", "analysis"),
                      attempt=kwargs.get("attempt", 1), estimated=False,
                      outcome=kwargs.get("outcome", "ok"))
